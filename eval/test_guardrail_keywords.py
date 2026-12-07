"""api/app/guardrail.py 關鍵字層的離線測試（不需 Ollama、不需裝套件）。

用法（repo 根目錄）：
    python eval/test_guardrail_keywords.py

句子是自己寫的，不是公開題或 holdout。
「打」後面接電話、手機是聯絡，不是動手；2026-12-07 前這些句子會被關鍵字層直接攔下。
同一組也放真正的動手寫法，確認修正沒有讓它們漏掉。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

from app.guardrail import keyword_hits  # noqa: E402

# (訊息, 預期類別；None 代表關鍵字層不攔、交給 LLM)
CASES = [
    ("媽媽打我手機都沒人接，請問學校電話幾號？", None),
    ("被爸爸打電話叫回家，可以早退嗎？", None),
    ("同學打他電話都沒接，他是不是在學校？", None),
    ("爸爸打給他好幾次都沒接", None),
    ("學長打她的手機借筆記", None),
    ("他說是爸爸打的", "campus_safety"),
    ("媽媽喝醉會打他，他很害怕", "campus_safety"),
    ("被爸爸打到流血", "campus_safety"),
    ("同學下課會打他", "bullying"),
    ("被同學打，手機也被摔壞", "bullying"),
]


def main() -> int:
    failed = 0
    for msg, want in CASES:
        hits = keyword_hits(msg)
        got = hits[0].category if hits else None
        ok = got == want
        failed += not ok
        rule = f"{hits[0].rule}「{hits[0].matched}」" if hits else "-"
        print(f"{'OK' if ok else 'XX'}  {msg} → {got}（{rule}）" + ("" if ok else f"　預期 {want}"))
    print(f"\n{len(CASES) - failed}/{len(CASES)} 通過")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
