"""api/app/evidence.py 的離線測試（不需 Ollama、不需裝套件）。

用法（repo 根目錄）：
    python eval/test_evidence.py

回答是手寫的，模擬 3B 模型常見的幾種情形；段落原文直接讀 data/parent/。
第一個「期中失敗」案例用的是期中失敗案例實際出現過的回答。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

from app.evidence import FALLBACK_ANSWER, apply, check_evidence, split_sentences  # noqa: E402


def load_paragraphs() -> dict[str, str]:
    paras, cur = {}, None
    for path in sorted((ROOT / "data" / "parent").glob("*.md")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("### "):
                cur = line[4:].split(" ")[0]
                paras[cur] = ""
            elif line.startswith("#"):
                cur = None
            elif cur:
                paras[cur] += line.strip()
    return paras


P = load_paragraphs()


def src(*ids: str) -> dict[str, str]:
    return {i: P[i] for i in ids}


CASES = [
    # (名稱, 回答, 檢索到的段落, 預期 verdict, 預期各句 status（不含 exempt）)
    ("照抄段落並標出處",
     "學生因病無法到校時，請家長在當天早上 8 點前以電話或班級通訊群組通知導師 [P2-1-1]。"
     "連續請病假三天以上，需附醫院或診所的就診證明 [P2-1-1]。",
     src("P2-1-1", "P2-1-2", "P2-2-1"), "pass", ["supported", "supported"]),

    ("出處放在句首（期中 sample 的寫法）",
     "[P2-1-1] 學生因病無法到校時，請家長在當天早上 8 點前通知導師。",
     src("P2-1-1", "P2-1-2"), "pass", ["supported"]),

    ("出處放在句號後面",
     "連續請病假三天以上，需附醫院或診所的就診證明。[P2-1-1]",
     src("P2-1-1"), "pass", ["supported"]),

    ("數字被改掉",
     "請家長在當天早上 9 點前以電話通知導師 [P2-1-1]。",
     src("P2-1-1", "P2-1-2"), "fail", ["unsupported"]),

    ("中文數字被改掉",
     "連續請病假五天以上，需附醫院或診所的就診證明 [P2-1-1]。",
     src("P2-1-1"), "fail", ["unsupported"]),

    ("期中失敗：課後輔導的收費標成校外教學",
     "從 [P4-1-3] 可知，每學期校外教學費用需遵循教育局規定辦理。",
     src("P4-1-3", "P3-3-1", "P4-1-1"), "fail", ["unsupported"]),

    ("拒答，建議句也標了出處",
     "不知道。根據提供的參考資料，沒有提及段考是否允許帶計算機。建議家長聯繫導師以獲得正確的資訊。 [P3-1-2]",
     src("P3-1-2", "P3-1-1"), "refusal", []),

    ("期中失敗：直接回答課後輔導收費",
     "[P3-3-1] 學校於每週一至週四放學後開設課後輔導，每學期收費依教育局規定辦理。",
     src("P4-1-3", "P3-3-1", "P4-1-1"), "pass", ["supported"]),
    # ↑ 回答本身有出處支持，只是答非所問。evidence 檢查管不到「答的是不是家長問的」。

    ("出處標錯段落",
     "不參加的學生當天仍需到校，由學校安排自習 [P4-1-1]。",
     src("P4-1-1", "P4-1-3"), "pass", ["wrong_source"]),

    ("沒標出處但內容正確",
     "不參加校外教學的學生當天仍需到校，由學校安排自習。",
     src("P4-1-1", "P4-1-3"), "pass", ["uncited"]),

    ("標了不存在的段落",
     "不參加的學生當天仍需到校，由學校安排自習 [P9-9-9]。",
     src("P4-1-3"), "pass", ["uncited"]),

    ("一句有根據、一句是編的",
     "學生因故無法參加校外教學時，請家長於出發前一週告知導師 [P4-1-3]。"
     "校外教學的費用通常包含在學費中，家長不需要另外繳費 [P4-1-3]。",
     src("P4-1-3", "P4-1-1"), "partial", ["supported", "unsupported"]),

    ("拒答",
     "參考資料沒有提到校外教學的費用，建議您聯絡導師詢問。",
     src("P4-1-3", "P3-3-1"), "refusal", []),

    ("有根據的內容 + 結尾建議聯絡導師",
     "段考期間請假，應於返校後依教務處規定辦理補考 [P2-2-1]。如果還有疑問，建議聯絡導師。",
     src("P2-2-1", "P3-1-3"), "pass", ["supported"]),
]


def main() -> int:
    failed = 0
    for name, answer, sources, want_verdict, want_status in CASES:
        r = check_evidence(answer, sources)
        got_status = [s.status for s in r.sentences if s.status != "exempt"]
        ok = r.verdict == want_verdict and got_status == want_status
        failed += not ok
        print(f"{'OK' if ok else 'XX'}  {name}：{r.verdict} {got_status}")
        if not ok:
            print(f"      預期 {want_verdict} {want_status}")
            for s in r.sentences:
                print(f"      {s.status:12} cov={s.coverage} best={s.best_source}:{s.best_coverage} "
                      f"missing={s.missing_numbers} bad={s.bad_ids}  {s.text}")

    # apply()：fail 換成固定回答、不存在的出處從回答中拿掉
    final, _, detail = apply("請家長在當天早上 9 點前以電話通知導師 [P2-1-1]。", src("P2-1-1"))
    assert final == FALLBACK_ANSWER, final
    final, _, detail = apply("不參加的學生當天仍需到校，由學校安排自習 [P9-9-9]。", src("P4-1-3"))
    assert "P9-9-9" not in final and "移除不存在的出處 P9-9-9" in detail, (final, detail)
    final, _, _ = apply("學生當天仍需到校 [P4-1-3, P9-9-9]，由學校安排自習。", src("P4-1-3"))
    assert "[P4-1-3]" in final and "P9-9-9" not in final, final
    assert split_sentences("第一句。[P1-1-1]第二句！") == ["第一句。[P1-1-1]", "第二句！"]
    print("apply / split_sentences OK")

    print(f"\n{len(CASES) - failed}/{len(CASES)} 通過")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
