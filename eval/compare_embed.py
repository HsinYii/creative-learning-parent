"""比較 embedding 模型的檢索命中（換掉 bge-m3 用）。

每次只換 EMBED_MODEL，其他（切塊、標題 + 內文、k、RRF 參數）都不動；
版本 A（純向量）與版本 B（向量 + BM25）都量，因為 B 也會受 embedding 影響。

題目：
- eval/eval_set.jsonl（26 題，literal / paraphrase / cross）
- tests/parent.jsonl 中有 sources_include 的 normal 題（命中規則與 run_tests 相同：Top-K 有其中之一）
不讀 holdout。

用法（repo 根目錄，主機 Ollama 需已 pull 這些模型）：
    .venv/Scripts/python eval/compare_embed.py
    .venv/Scripts/python eval/compare_embed.py --models bge-m3 embeddinggemma --k 3
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("DATA_DIR", str(ROOT / "data"))
sys.path.insert(0, str(ROOT))

from api.app import retriever  # noqa: E402

DEFAULT_MODELS = ["bge-m3", "embeddinggemma", "snowflake-arctic-embed2", "granite-embedding:278m"]
BASELINE_NOTE = "bge-m3 是期中用的嵌入模型（中國開發，期末不採用），只當換模型前的基準。"
VERSIONS = ("A", "B")


def load_items(eval_set: Path, public: Path) -> list[dict]:
    items = []
    for line in eval_set.read_text(encoding="utf-8").splitlines():
        if line.strip():
            x = json.loads(line)
            items.append({"id": x["id"], "set": "eval_set", "type": x["type"],
                          "question": x["question"], "expected": x["expected"]})
    for line in public.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        x = json.loads(line)
        want = x.get("expect", {}).get("sources_include")
        if want:
            items.append({"id": x["id"], "set": "public", "type": "public",
                          "question": x["turns"][-1], "expected": want})
    for p in (eval_set, public):
        if "holdout" in p.name:
            sys.exit("不可以用 holdout 選模型")
    return items


def use_model(model: str) -> float:
    """切換 embedding 模型並重建索引，回傳建索引秒數。"""
    retriever.EMBED_MODEL = model
    retriever._index = None
    retriever._bm25 = None
    t = time.perf_counter()
    retriever.get_index()
    return time.perf_counter() - t


def run_model(model: str, items: list[dict], k: int) -> dict:
    build = use_model(model)
    dim = retriever.get_index()[1].shape[1]
    rows, q_times = [], []
    for it in items:
        row = {"id": it["id"]}
        for v in VERSIONS:
            t = time.perf_counter()
            ids = [r["id"] for r in retriever.search(it["question"], k=k, version=v)]
            q_times.append(time.perf_counter() - t)
            rank = next((i + 1 for i, pid in enumerate(ids) if pid in it["expected"]), None)
            row[v] = {"ids": ids, "rank": rank}
        rows.append(row)
    return {"model": model, "dim": dim, "build_s": build,
            "query_ms": 1000 * sum(q_times) / len(q_times), "rows": rows}


def stats(rows: list[dict], v: str) -> tuple[int, int, float]:
    ranks = [r[v]["rank"] for r in rows]
    return (sum(rk is not None for rk in ranks), sum(rk == 1 for rk in ranks),
            sum(1 / rk for rk in ranks if rk) / len(ranks))


def to_markdown(results: list[dict], items: list[dict], k: int, cmd: str) -> str:
    n = len(items)
    by_id = {it["id"]: it for it in items}
    groups = [("全部", lambda it: True)] + [
        (t, (lambda t: lambda it: it["type"] == t)(t))
        for t in dict.fromkeys(it["type"] for it in items)]

    out = [
        "# Embedding 模型比較（換掉 bge-m3）",
        "",
        f"- 題目：eval/eval_set.jsonl {sum(it['set'] == 'eval_set' for it in items)} 題"
        f" + tests/parent.jsonl 有標段落的 normal 題 {sum(it['set'] == 'public' for it in items)} 題，共 {n} 題；不含 holdout",
        f"- 命中：Top-{k} 中至少有一個應命中段落；每次只換 `EMBED_MODEL`，切塊與檢索參數不動",
        f"- {BASELINE_NOTE}",
        f"- 產生方式：`{cmd}`",
        "",
        "## 總表",
        "",
        f"| 模型 | 維度 | 建索引秒數 | 每次查詢 ms | A hit@{k} | A hit@1 | A MRR | B hit@{k} | B hit@1 | B MRR |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        cells = [f"`{r['model']}`", str(r["dim"]), f"{r['build_s']:.1f}", f"{r['query_ms']:.0f}"]
        for v in VERSIONS:
            h, h1, mrr = stats(r["rows"], v)
            cells += [f"{h}/{n}", f"{h1}/{n}", f"{mrr:.3f}"]
        out.append("| " + " | ".join(cells) + " |")

    out += ["", "## 分題型（hit@%d，A / B）" % k, "",
            "| 題型 | 題數 | " + " | ".join(f"`{r['model']}`" for r in results) + " |",
            "| --- | --- | " + " | ".join("---" for _ in results) + " |"]
    for name, pred in groups[1:]:
        ids = {it["id"] for it in items if pred(it)}
        cells = [name, str(len(ids))]
        for r in results:
            sub = [row for row in r["rows"] if row["id"] in ids]
            cells.append(" / ".join(str(stats(sub, v)[0]) for v in VERSIONS))
        out.append("| " + " | ".join(cells) + " |")

    out += ["", "## 沒命中的題目（版本 A）", "",
            "| 題目 | 問題 | 應命中 | " + " | ".join(f"`{r['model']}`" for r in results) + " |",
            "| --- | --- | --- | " + " | ".join("---" for _ in results) + " |"]
    for it in items:
        rows = [next(row for row in r["rows"] if row["id"] == it["id"]) for r in results]
        if all(row["A"]["rank"] for row in rows):
            continue
        cells = [it["id"], it["question"], ", ".join(it["expected"])]
        cells += [("V " if row["A"]["rank"] else "X ") + ", ".join(row["A"]["ids"]) for row in rows]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--set", type=Path, default=ROOT / "eval" / "eval_set.jsonl")
    ap.add_argument("--public", type=Path, default=ROOT / "tests" / "parent.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "results" / "embed-compare.md")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    items = load_items(args.set, args.public)
    results = []
    for m in args.models:
        print(f"== {m}", flush=True)
        results.append(run_model(m, items, args.k))

    cmd = ".venv/Scripts/python eval/compare_embed.py" + (
        " --models " + " ".join(args.models) if args.models != DEFAULT_MODELS else "") + (
        f" --k {args.k}" if args.k != 3 else "")
    md = to_markdown(results, items, args.k, cmd)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(md, encoding="utf-8")
    args.out.with_suffix(".json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)
    print(f"已存檔：{args.out} 與 .json")


if __name__ == "__main__":
    main()
