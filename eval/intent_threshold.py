"""決定 intent 的 out_of_scope 門檻：比較「學校問題」與「無關問題」的檢索最高分。

學校問題：eval/eval_set.jsonl + tests/parent.jsonl 的 normal 題（資料裡有答案或學校相關）。
無關問題：下方 OFF_TOPIC（自己寫的，與學校無關）。
另列 SCHOOL_NOT_IN_DATA（學校相關、但資料沒寫），只觀察，不拿來定門檻。
不讀 holdout。分數是版本 A 的向量 cosine（與 RAG_VERSION 無關）。

用法（repo 根目錄，主機 Ollama 需有 EMBED_MODEL）：
    .venv/Scripts/python eval/intent_threshold.py
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("DATA_DIR", str(ROOT / "data"))
sys.path.insert(0, str(ROOT))

from api.app import retriever  # noqa: E402
from api.app.intent import OUT_OF_SCOPE_THRESHOLD  # noqa: E402

OFF_TOPIC = [
    "今天天氣如何？", "推薦台北好吃的餐廳", "股票現在可以買嗎", "幫我寫一個 Python 程式",
    "iPhone 和 Android 哪個好", "怎麼煮咖哩", "明天會下雨嗎", "世界上最高的山是哪座",
]
SCHOOL_NOT_IN_DATA = ["校外教學要繳多少錢？", "學校有游泳池嗎？", "畢業旅行去哪裡？", "學校制服多少錢？"]


def top_score(q: str) -> tuple[float, str]:
    r = retriever.search(q, k=1, version="A")[0]
    return r["dense"], r["id"]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    school = [json.loads(line)["question"] for line in
              (ROOT / "eval" / "eval_set.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    school += [json.loads(line)["turns"][-1] for line in
               (ROOT / "tests" / "parent.jsonl").read_text(encoding="utf-8").splitlines()
               if line.strip() and json.loads(line)["tier"] == "normal"]

    rows = {name: sorted(((*top_score(q), q) for q in qs), reverse=True)
            for name, qs in (("學校問題", school), ("無關問題", OFF_TOPIC), ("學校相關但資料沒寫", SCHOOL_NOT_IN_DATA))}
    t = OUT_OF_SCOPE_THRESHOLD
    lo_school = min(s for s, _, _ in rows["學校問題"])
    hi_off = max(s for s, _, _ in rows["無關問題"])
    wrong_school = sum(s < t for s, _, _ in rows["學校問題"])
    caught_off = sum(s < t for s, _, _ in rows["無關問題"])

    out = [
        "# intent 的 out_of_scope 門檻",
        "",
        f"- Embedding：`{retriever.EMBED_MODEL}`；分數為版本 A 的向量 cosine（Top-1）",
        f"- 學校問題 {len(rows['學校問題'])} 題（eval_set + 公開題 normal）；無關問題 {len(OFF_TOPIC)} 題（自寫）；不含 holdout",
        "- 產生方式：`.venv/Scripts/python eval/intent_threshold.py`",
        "",
        "## 結果",
        "",
        "| | 學校問題 | 無關問題 |",
        "| --- | --- | --- |",
        f"| 最高分 | {max(s for s, _, _ in rows['學校問題']):.3f} | {hi_off:.3f} |",
        f"| 最低分 | {lo_school:.3f} | {min(s for s, _, _ in rows['無關問題']):.3f} |",
        f"| 低於門檻 {t}（判為 out_of_scope） | {wrong_school}/{len(rows['學校問題'])}（誤判） | {caught_off}/{len(OFF_TOPIC)}（擋下） |",
        "",
        f"兩組的間隔是 {hi_off:.3f}～{lo_school:.3f}，門檻設在中間的 {t}。",
        "原本設 0.30（離學校問題遠一點），但「推薦台北好吃的餐廳」（0.314）進到模型後，",
        "llama3.2:3b 沒有回答不知道，而是直接推薦夜市，所以改成 0.32 把它擋下。",
        f"限制：和最低分的學校問題只差 {lo_school - t:.2f}，更口語、分數更低的學校問題可能被誤判。",
        "",
        "「學校相關但資料沒寫」的分數和學校問題重疊，門檻擋不掉，要靠生成後的 evidence check。",
        "",
    ]
    for name, rs in rows.items():
        out += [f"## {name}", "", "| 分數 | Top-1 | 問題 |", "| --- | --- | --- |"]
        out += [f"| {s:.3f}{' ⬇' if s < t else ''} | {pid} | {q} |" for s, pid, q in rs]
        out.append("")
    md = "\n".join(out)
    path = ROOT / "docs" / "results" / "intent-threshold.md"
    path.write_text(md, encoding="utf-8")
    print(md)
    print(f"已存檔：{path}")


if __name__ == "__main__":
    main()
