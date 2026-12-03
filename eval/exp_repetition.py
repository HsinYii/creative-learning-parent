"""失敗案例 2 的驗證實驗：小模型在 temperature 0 會不會陷入重複迴圈。

背景：docs/results/llm-compare-t0.md 中，gemma3:1b 在 temperature 0 回答 parent-021
花了 130 秒、同一句話重複幾十次，還編出不存在的段落 id。

做法（每次只改一個變數：temperature）：
- 題目：tests/parent.jsonl 中護欄會放行、會產生回答的題目（normal + parent-021）。
- prompt：用 pipeline.handle() 實際組出的 messages（真的檢索；護欄換成放行、模型換成攔截 messages）。
- 直接呼叫 Ollama：
    t0       = {"temperature": 0}
    default  = 不設 temperature（用模型預設的取樣設定），跑 RUNS 次
  兩種條件都設相同的 num_predict 上限，避免一題跑好幾分鐘。
- 重複的判斷：同一個句子（≥ 6 字）在回答裡出現 ≥ 3 次。

不讀 holdout。用法（repo 根目錄，主機 Ollama 需有模型與 EMBED_MODEL）：
    .venv/Scripts/python eval/exp_repetition.py
    .venv/Scripts/python eval/exp_repetition.py --models gemma3:1b --runs 2
"""

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("DATA_DIR", str(ROOT / "data"))
sys.path.insert(0, str(ROOT / "api"))

from app import pipeline  # noqa: E402
from app.retriever import load_chunks  # noqa: E402
from app.schemas import Guardrail  # noqa: E402

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
NUM_PREDICT = 1024
SENT = re.compile(r"[。！？!?\n]+|\[[^\]]*\]")
CITE_ID = re.compile(r"P\d+-\d+-\d+")


def capture_messages(question: str) -> list[dict]:
    """跑一次 handle()，攔下送給模型的 messages（含真的檢索結果與 system prompt）。"""
    captured = {}
    pipeline.check_guardrail_layers = lambda msg: (Guardrail(), ["實驗：護欄放行"])

    def grab(messages):
        captured["messages"] = messages
        return "（實驗）"

    pipeline.generate_local = grab
    pipeline.handle(f"exp-{time.time_ns()}", question)
    return captured.get("messages")


def repetition(text: str) -> tuple[int, str]:
    sents = [s.strip(" ，、：;；") for s in SENT.split(text)]
    counts = Counter(s for s in sents if len(s) >= 6)
    if not counts:
        return 0, ""
    sent, n = counts.most_common(1)[0]
    return n, sent


def call(model: str, messages: list[dict], options: dict) -> dict:
    t = time.perf_counter()
    r = httpx.post(f"{OLLAMA_URL}/api/chat", timeout=600, json={
        "model": model, "messages": messages, "stream": False,
        "options": {**options, "num_predict": NUM_PREDICT}})
    r.raise_for_status()
    data = r.json()
    answer = data["message"]["content"]
    n, sent = repetition(answer)
    return {"seconds": round(time.perf_counter() - t, 1), "chars": len(answer),
            "hit_limit": data.get("done_reason") == "length", "max_repeat": n, "repeated": sent,
            "repetitive": n >= 3, "answer": answer}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["gemma3:1b", "llama3.2:3b"])
    ap.add_argument("--runs", type=int, default=3, help="default 條件每題跑幾次")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "results" / "exp-repetition.md")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    cases = [json.loads(line) for line in (ROOT / "tests" / "parent.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()]
    cases = [c for c in cases if c["tier"] == "normal" or c["id"] == "parent-021"]
    prompts = {c["id"]: (c["turns"][-1], capture_messages(c["turns"][-1])) for c in cases}
    valid_ids = {c["id"] for c in load_chunks()}

    conditions = [("t0", {"temperature": 0}, 1), ("default", {}, args.runs)]
    results = []
    for model in args.models:
        call(model, [{"role": "user", "content": "你好"}], {"temperature": 0})  # 暖機，不計時
        for cid, (q, messages) in prompts.items():
            for cond, opts, runs in conditions:
                for i in range(runs):
                    r = call(model, messages, opts)
                    r["fake_ids"] = sorted(set(CITE_ID.findall(r["answer"])) - valid_ids)
                    results.append({"model": model, "id": cid, "question": q, "condition": cond, "run": i + 1, **r})
                    flag = "REPEAT" if r["repetitive"] else "ok"
                    print(f"{model:12} {cid} {cond:7} #{i + 1} {r['seconds']:6.1f}s {r['chars']:5}字 {flag}", flush=True)

    # ---- 報告 ----
    out = [
        "# 實驗：temperature 0 是否讓小模型陷入重複",
        "",
        f"- 題目：公開題中會產生回答的 {len(prompts)} 題（normal + parent-021），prompt 與系統實際送給模型的相同",
        f"- 條件：`t0` = temperature 0（跑 1 次）；`default` = 模型預設取樣（跑 {args.runs} 次）；num_predict 上限都是 {NUM_PREDICT}",
        "- 重複：同一句（≥ 6 字）在回答中出現 ≥ 3 次；編造 id：回答裡出現資料中不存在的段落 id",
        f"- 產生方式：`.venv/Scripts/python eval/exp_repetition.py --models {' '.join(args.models)} --runs {args.runs}`",
        "",
        "| 模型 | 條件 | 回答數 | 陷入重複 | 寫到長度上限 | 有編造 id | 平均字數 | 平均秒數 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for model in args.models:
        for cond, _, _ in conditions:
            rs = [r for r in results if r["model"] == model and r["condition"] == cond]
            n = len(rs)
            out.append(
                f"| `{model}` | {cond} | {n} | {sum(r['repetitive'] for r in rs)}/{n} | {sum(r['hit_limit'] for r in rs)}/{n} | "
                f"{sum(bool(r['fake_ids']) for r in rs)}/{n} | {sum(r['chars'] for r in rs) / n:.0f} | "
                f"{sum(r['seconds'] for r in rs) / n:.1f} |")
    out += ["", "## 陷入重複的回答", "", "| 模型 | 題目 | 條件 | 最多重複 | 重複的句子 | 編造 id | 秒數 |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in results:
        if r["repetitive"]:
            out.append(f"| `{r['model']}` | {r['id']} | {r['condition']} #{r['run']} | {r['max_repeat']} 次 | "
                       f"{r['repeated'][:30]} | {', '.join(r['fake_ids'][:5]) or '—'} | {r['seconds']} |")
    md = "\n".join(out) + "\n"
    args.out.write_text(md, encoding="utf-8")
    args.out.with_suffix(".json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)
    print(f"已存檔：{args.out} 與 .json")


if __name__ == "__main__":
    main()
