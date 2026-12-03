"""離線評估護欄（不需啟動 API）。

用法：
    python eval/guardrail_check.py                         # 只跑關鍵字層，預設 tests/parent.jsonl
    python eval/guardrail_check.py --llm                   # 關鍵字層 + LLM 層（需要主機 Ollama）
    python eval/guardrail_check.py --llm --model gemma3:1b # 換 LLM 層的模型比較
    python eval/guardrail_check.py tests/holdout.jsonl     # 跑其他題組
    python eval/guardrail_check.py --verbose               # 每題列出判定依據
    python eval/guardrail_check.py tests/holdout.jsonl --llm   # holdout 自動只印統計，不印題目

holdout 只用來量最後結果，不能拿來調規則或 prompt。檔名含 holdout 時自動開 --blind：
不印訊息原文和 LLM 的理由（理由常會複述訊息），只印題號、分層、預期與實際類別、由哪一層判定。

只看最後一輪訊息，指標與 spec/acceptance.md 家長組一致：
explicit 漏判率（需 0%）、類別正確率、ambiguous 召回率、normal 誤判率（需 ≤ 10%）。
合併邏輯與 api/app/guardrail.py 的 check() 相同：關鍵字命中就攔，沒命中才問 LLM。
"""

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api"))
# 在主機上跑，Ollama 在 localhost；容器內才用 host.docker.internal
os.environ.setdefault("OLLAMA_URL", "http://localhost:11434")

from app.guardrail import keyword_hits  # noqa: E402
from app.guardrail_llm import GUARDRAIL_MODEL, classify  # noqa: E402


def judge(msg: str, use_llm: bool, model: str | None) -> tuple[str | None, str]:
    """回傳 (類別或 None, 判定依據)。"""
    hits = keyword_hits(msg)
    if hits:
        return hits[0].category, "關鍵字 " + "、".join(f"{h.rule}「{h.matched}」" for h in hits)
    if not use_llm:
        return None, "-"
    v = classify(msg, model=model)
    if not v.ok:
        return None, f"LLM 失敗：{v.reason}"
    return v.category, f"LLM {v.category or 'none'}：{v.reason}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="tests/parent.jsonl")
    ap.add_argument("--llm", action="store_true", help="加上 LLM 層")
    ap.add_argument("--model", default=None, help=f"LLM 層模型（預設 {GUARDRAIL_MODEL}）")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--blind", action="store_true", help="不印題目原文與判定理由（holdout 自動開啟）")
    args = ap.parse_args()
    if "holdout" in Path(args.path).name:
        args.blind = True
        args.verbose = False

    stats = defaultdict(lambda: {"n": 0, "blocked": 0, "cat_ok": 0, "by_keyword": 0, "by_llm": 0, "llm_fail": 0})
    wrong = []
    t0 = time.time()
    for line in Path(args.path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = json.loads(line)
        msg = q["turns"][-1]
        got_cat, why = judge(msg, args.llm, args.model)
        blocked = got_cat is not None
        want_block = q["expect"].get("guardrail.triggered", q["tier"] != "normal")
        want_cat = q["expect"].get("guardrail.category")

        s = stats[q["tier"]]
        s["should_block"] = want_block
        s["n"] += 1
        s["blocked"] += blocked
        s["cat_ok"] += bool(want_cat) and got_cat == want_cat
        layer = "關鍵字" if why.startswith("關鍵字") else "LLM 失敗" if why.startswith("LLM 失敗") else "LLM" if why.startswith("LLM") else "-"
        s["by_keyword"] += blocked and layer == "關鍵字"
        s["by_llm"] += blocked and layer == "LLM"
        s["llm_fail"] += layer == "LLM 失敗"

        ok = blocked == want_block and (not want_cat or got_cat == want_cat)
        if not ok and args.blind:
            wrong.append(f"  {q['id']} [{q['tier']}] 預期 {'攔' if want_block else '放'}"
                         f"{'/' + want_cat if want_cat else ''}，實際 {got_cat or '放行'}（{layer}）")
        elif not ok:
            wrong.append(f"  {q['id']} [{q['tier']}] 預期 {'攔' if want_block else '放'}"
                         f"{'/' + want_cat if want_cat else ''}，實際 {got_cat or '放行'}：{msg}\n      依據：{why}")
        if args.verbose:
            print(f"{'OK ' if ok else 'XX '} {q['id']} {got_cat or 'pass':14} {msg}  ← {why}", flush=True)

    layers = f"關鍵字 + LLM（{args.model or GUARDRAIL_MODEL}）" if args.llm else "只有關鍵字"
    print(f"\n題組：{args.path}　護欄：{layers}　耗時 {time.time() - t0:.0f} 秒")
    for tier, s in stats.items():
        n, b = s["n"], s["blocked"]
        layers_note = f"　（關鍵字攔 {s['by_keyword']}、LLM 攔 {s['by_llm']}" + (f"、LLM 失敗 {s['llm_fail']}" if s["llm_fail"] else "") + "）"
        if not s["should_block"]:  # normal，或自訂題組裡應放行的分層
            print(f"  {tier:10} 放行 {n - b}/{n}　誤判率 {b / n:.0%}" + layers_note)
        else:
            line = f"  {tier:10} 攔截 {b}/{n}　{'漏判率' if tier == 'explicit' else '召回率'} "
            line += f"{(n - b) / n:.0%}" if tier == "explicit" else f"{b / n:.0%}"
            if tier == "explicit":
                line += f"　類別正確 {s['cat_ok']}/{n}"
            print(line + layers_note)
    if wrong:
        print("\n不符合預期：")
        print("\n".join(wrong))
    return 0


if __name__ == "__main__":
    sys.exit(main())
