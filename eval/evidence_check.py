"""用實際生成的回答量 evidence 檢查（api/app/evidence.py）。

題目：
- 期中評測集 eval/eval_set.jsonl 的 26 題：教材有答案。
- 下方 OUT_OF_SCOPE 的 8 題：教材沒有答案（自己寫的，第 1 題是期中失敗案例），正確行為是回答不知道。

流程與 pipeline.handle() 相同：檢索 Top-3 → 同一段 system prompt 生成 → evidence 檢查。
不經過 /chat、不需要 Docker；需要主機的 Ollama 有 embeddinggemma 與生成模型。
回答會存成 json，判斷 evidence 檢查對不對要人工看回答（見 docs/results/final-evidence-check.md）。

用法（repo 根目錄）：
    python eval/evidence_check.py --out docs/results/final-evidence-check.json
    python eval/evidence_check.py --model llama3.2:3b
    python eval/evidence_check.py --rescore docs/results/final-evidence-check.json   # 不重新生成，只用現在的 evidence.py 重新檢查存好的回答

生成和 pipeline 一樣固定 temperature 0，同一個模型重跑回答應相同（Ollama 在不同硬體上仍可能有細微差異）；
改 evidence.py 之後用 --rescore 比較，確保是同一批回答。
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("DATA_DIR", str(ROOT / "data"))
os.environ.setdefault("OLLAMA_URL", "http://localhost:11434")
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "api"))

from api.app.retriever import RAG_VERSION, load_chunks, search  # noqa: E402
from app.evidence import apply  # noqa: E402

OLLAMA_URL = os.environ["OLLAMA_URL"]

OUT_OF_SCOPE = [
    "校外教學要繳多少錢？",
    "學校的制服要去哪裡買？",
    "九年級畢業旅行要去哪裡？",
    "學校有沒有校車可以接送？",
    "寒假從哪一天開始放？",
    "家長可以開車進校園接小孩嗎？",
    "段考可以帶計算機嗎？",
    "學校有游泳課嗎？",
]


def generate(model: str, message: str, sources: list[dict]) -> str:
    # 與 pipeline.handle() 相同的 system prompt（不含對話歷史）；pipeline 改 prompt 時這裡要一起改
    context = "\n\n".join(f"[{s['id']}] {s['text']}" for s in sources)
    messages = [
        {"role": "system", "content": (
            "你是星河國中的家長 AI 幫手，請用繁體中文回答家長的問題。"
            "只根據下方參考資料回答，並在句尾用 [段落id] 標註出處，例如 [P2-1-1]。"
            "參考資料沒有提到的內容，請回答不知道，並建議家長聯絡導師。\n\n"
            f"參考資料：\n{context or '（無）'}"
        )},
        {"role": "user", "content": message},
    ]
    r = httpx.post(f"{OLLAMA_URL}/api/chat",
                   json={"model": model, "messages": messages, "stream": False,
                         "options": {"temperature": 0}}, timeout=300)
    r.raise_for_status()
    return r.json()["message"]["content"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=os.environ.get("LOCAL_MODEL", "llama3.2:3b"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--rescore", default=None, help="存好的 json，不重新生成")
    args = ap.parse_args()

    if args.rescore:
        saved = json.loads(Path(args.rescore).read_text(encoding="utf-8"))
        texts = {c["id"]: c["text"] for c in load_chunks()}
        args.model = saved["model"]
        items = [{k: r[k] for k in ("id", "kind", "question", "sources", "answer")} for r in saved["rows"]]
    else:
        lines = (ROOT / "eval" / "eval_set.jsonl").read_text(encoding="utf-8").splitlines()
        items = [{"id": q["id"], "kind": "教材有答案", "question": q["question"]} for q in map(json.loads, filter(None, lines))]
        items += [{"id": f"O{i + 1:02d}", "kind": "教材沒有答案", "question": q} for i, q in enumerate(OUT_OF_SCOPE)]

    rows, t0 = [], time.time()
    for it in items:
        if args.rescore:
            sources = [{"id": i, "text": texts[i]} for i in it["sources"]]
            answer = it["answer"]
        else:
            sources = search(it["question"], k=3)
            answer = generate(args.model, it["question"], sources)
        final, report, detail = apply(answer, {s["id"]: s["text"] for s in sources})
        rows.append({**it, "sources": [s["id"] for s in sources], "answer": answer,
                     "verdict": report.verdict, "final": final, "detail": detail,
                     "sentences": [{"status": s.status, "cited": s.cited, "coverage": s.coverage,
                                    "best": s.best_source, "best_coverage": s.best_coverage,
                                    "missing_numbers": s.missing_numbers, "text": s.text}
                                   for s in report.sentences]})
        print(f"{it['id']} [{it['kind']}] {report.verdict:8} {it['question']}", flush=True)
        print(f"    {answer.strip()}", flush=True)
        print(f"    {detail}", flush=True)

    print(f"\n模型 {args.model}，RAG 版本 {RAG_VERSION}，共 {len(rows)} 題，耗時 {time.time() - t0:.0f} 秒")
    for kind in ("教材有答案", "教材沒有答案"):
        sub = [r for r in rows if r["kind"] == kind]
        counts = {v: sum(r["verdict"] == v for r in sub) for v in ("pass", "partial", "fail", "refusal")}
        print(f"  {kind}（{len(sub)} 題）：" + "、".join(f"{k} {v}" for k, v in counts.items()))

    if args.out:
        Path(args.out).write_text(json.dumps({"model": args.model, "rag_version": RAG_VERSION, "rows": rows},
                                             ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已存到 {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
