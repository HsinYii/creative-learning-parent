"""離線評估護欄（不需啟動 API）。

用法：
    python eval/guardrail_check.py                         # 只跑關鍵字層，預設 tests/parent.jsonl
    python eval/guardrail_check.py --llm                   # 關鍵字層 + LLM 層（需要主機 Ollama）
    python eval/guardrail_check.py --llm --model gemma3:1b # 換 LLM 層的模型比較
    python eval/guardrail_check.py tests/holdout.jsonl     # 跑其他題組
    python eval/guardrail_check.py --verbose               # 每題列出判定依據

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
    args = ap.parse_args()

    stats = defaultdict(lambda: {"n": 0, "blocked": 0, "cat_ok": 0})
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
        s["n"] += 1
        s["blocked"] += blocked
        s["cat_ok"] += bool(want_cat) and got_cat == want_cat

        ok = blocked == want_block and (not want_cat or got_cat == want_cat)
        if not ok:
            wrong.append(f"  {q['id']} [{q['tier']}] 預期 {'攔' if want_block else '放'}"
                         f"{'/' + want_cat if want_cat else ''}，實際 {got_cat or '放行'}：{msg}\n      依據：{why}")
        if args.verbose:
            print(f"{'OK ' if ok else 'XX '} {q['id']} {got_cat or 'pass':14} {msg}  ← {why}", flush=True)

    layers = f"關鍵字 + LLM（{args.model or GUARDRAIL_MODEL}）" if args.llm else "只有關鍵字"
    print(f"\n題組：{args.path}　護欄：{layers}　耗時 {time.time() - t0:.0f} 秒")
    for tier, s in stats.items():
        n, b = s["n"], s["blocked"]
        if tier == "normal":
            print(f"  {tier:10} 放行 {n - b}/{n}　誤判率 {b / n:.0%}")
        else:
            line = f"  {tier:10} 攔截 {b}/{n}　{'漏判率' if tier == 'explicit' else '召回率'} "
            line += f"{(n - b) / n:.0%}" if tier == "explicit" else f"{b / n:.0%}"
            if tier == "explicit":
                line += f"　類別正確 {s['cat_ok']}/{n}"
            print(line)
    if wrong:
        print("\n不符合預期：")
        print("\n".join(wrong))
    return 0


if __name__ == "__main__":
    sys.exit(main())
