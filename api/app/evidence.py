"""生成後的 evidence 檢查：回答的每一句，是否真的被它標的段落支持。

期中失敗案例（docs/results/eval-failure-out-of-scope.md）：問「校外教學要繳多少錢？」，
教材沒有答案，模型卻把 P3-3-1 課後輔導的「收費依教育局規定」說成校外教學的費用，
還標成 P4-1-3。system prompt 已經要求「只根據參考資料、標出處」，但 3B 模型不一定照做，
所以生成後再檢查一次。

做法（不呼叫模型，結果固定、可重現，換生成模型也不用改）：
1. 把回答切成句子，找出每句標的 [段落id]。
2. 段落 id 必須在這次檢索到的 sources 裡，否則是「出處不存在」。
3. 用「兩字詞重疊率」看句子內容有多少出現在所標段落裡；句子裡的數字（8 點、三天、1953）必須出現在段落裡。數字是最容易被編造、也最影響家長的部分。
4. 拒答（「不知道」）和「建議聯絡導師」這類句子不需要出處。

判定：
- pass：每一句有內容的句子都找得到支持（標錯出處但內容在其他段落找得到，也算 pass，trace 會註明）。
- partial：部分句子教材找不到，保留回答，trace 列出是哪幾句。
- fail：沒有任何一句找得到支持，回答換成「教材找不到，請聯絡導師」。

限制：重疊率只看字面，換句話說很多的正確回答（「所以您的孩子參加比賽時…」這類結論句）
可能被判成找不到，但這只會讓 trace 多一行註記，不會改掉回答；
否定或條件寫反（「需要」寫成「不需要」、病假套用事假的規定）字面重疊仍高，抓不到；
段落有支持但答非所問（問校外教學費用，答課後輔導收費）也抓不到。
"""

import re
from dataclasses import dataclass, field

# 句子內容至少有這個比例的兩字詞出現在段落裡，才算被支持。
# 0.5 / 0.45 / 0.4 用 eval/evidence_check.py 比較過，見 docs/results/final-evidence-check.md
SUPPORT_THRESHOLD = 0.4
# 去掉出處和標點後少於這麼多字的句子（「好的。」）不檢查
MIN_CHARS = 6

FALLBACK_ANSWER = "教材裡找不到這個問題的資料，建議直接聯絡導師詢問。"

_ID = r"P\d+-\d+-\d+"
# [P2-1-1]、【P2-1-1】、[P2-1-1, P2-2-1]、[P2-1-1][P2-2-1]
_CITE = re.compile(r"[\[【［]\s*(" + _ID + r"(?:\s*[,，、;；]\s*" + _ID + r")*)\s*[\]】］]")
_SENT_END = re.compile(r"(?<=[。！？!?\n])")
_LEAD = re.compile(r"^(根據(參考)?資料|依據(參考)?資料|參考資料(中)?(提到|指出)|家長您好|您好)[，,：:]?")
_REFUSE = re.compile(r"不知道|找不到|沒有提到|沒有提及|未提及|沒有相關|無法回答|沒有說明|並未說明")
_ADVICE = re.compile(r"(建議|可以|請|歡迎|應該|不妨|最好).{0,15}(聯絡|聯繫|詢問|洽詢|請教|確認|向).{0,8}(導師|老師|學校|處室|輔導室|學務處|教務處|總務處|行政)")

_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}
_CN_NUM = re.compile(r"[零一二兩三四五六七八九十]+(?=[天日次點分週周年個節成折堂位名元月號])")
_AR_NUM = re.compile(r"\d+")


@dataclass
class SentenceCheck:
    text: str
    cited: list[str]
    status: str  # supported / wrong_source / uncited / unsupported / bad_id_only / exempt
    coverage: float = 0.0  # 對所標段落的重疊率（沒標或標錯時為 0）
    best_source: str | None = None  # 重疊率最高的檢索段落
    best_coverage: float = 0.0
    missing_numbers: list[str] = field(default_factory=list)
    bad_ids: list[str] = field(default_factory=list)  # 標了但不在這次檢索結果裡


@dataclass
class EvidenceReport:
    verdict: str  # pass / partial / fail / refusal
    sentences: list[SentenceCheck]

    def count(self, status: str) -> int:
        return sum(s.status == status for s in self.sentences)


def _cn_to_int(s: str) -> int | None:
    # 只處理 0～99，教材裡的數字都在這個範圍
    if s == "十":
        return 10
    if "十" in s:
        tens, _, ones = s.partition("十")
        t = _CN_DIGIT.get(tens, 1) if tens else 1
        o = _CN_DIGIT.get(ones, 0) if ones else 0
        if (tens and tens not in _CN_DIGIT) or (ones and ones not in _CN_DIGIT):
            return None
        return t * 10 + o
    if len(s) == 1:
        return _CN_DIGIT.get(s)
    return None  # 「一二」這類不是數字


def _numbers(text: str) -> set[int]:
    nums = {int(n) for n in _AR_NUM.findall(text)}
    for n in _CN_NUM.findall(text):
        v = _cn_to_int(n)
        # 「一」太常出現在非數字的詞裡（一起、一直、一次就好），只算 2 以上
        if v is not None and v >= 2:
            nums.add(v)
    return nums


def _clean(text: str) -> str:
    text = _CITE.sub("", text)
    text = _LEAD.sub("", text.strip())
    # 只留中文字、英文、數字
    return "".join(ch for ch in text if ch.isalnum())


def _bigrams(text: str) -> set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _coverage(sentence: str, source_text: str) -> float:
    sb = _bigrams(sentence)
    if not sb:
        return 0.0
    return len(sb & _bigrams(_clean(source_text))) / len(sb)


_LEADING_CITES = re.compile(r"^\s*(?:" + _CITE.pattern + r"\s*)+")


def split_sentences(answer: str) -> list[str]:
    """切句。模型常把出處放在句號後面（「…證明。[P2-1-1]下一句」），
    句首的出處若前一句沒有出處，就算前一句的；前一句已有出處，才算這一句的（「[P2-1-1] 學生因病…」）。"""
    parts = [p for p in _SENT_END.split(answer) if p.strip()]
    out: list[str] = []
    for p in parts:
        m = _LEADING_CITES.match(p)
        if out and m and not _CITE.search(out[-1]):
            out[-1] += m.group(0).strip()
            p = p[m.end():]
        if not p.strip():
            continue
        if out and not _clean(p):
            out[-1] += p
        else:
            out.append(p)
    return [s.strip() for s in out]


def check_sentence(sentence: str, sources: dict[str, str]) -> SentenceCheck:
    cited = [pid.strip() for group in _CITE.findall(sentence) for pid in re.split(r"[,，、;；]", group)]
    content = _clean(sentence)
    sc = SentenceCheck(text=sentence, cited=cited, status="exempt")
    sc.bad_ids = [pid for pid in cited if pid not in sources]
    valid = [pid for pid in cited if pid in sources]

    if len(content) < MIN_CHARS or _REFUSE.search(content):
        return sc

    # 數字要在去掉標點之前取：_clean 會把「8:00–16:30」黏成 8001630
    nums = _numbers(_CITE.sub("", sentence))
    # 「建議聯絡導師」這類建議不需要出處（模型有時也會替它標一個出處）。
    # 仍然照常檢查：找得到支持就算 supported，找不到才豁免。
    # 否則「家長可以每天查看聯絡簿，確認導師…」這種有內容的句子會因為長得像建議句而沒被檢查。
    advice = bool(_ADVICE.search(content)) and not nums

    def score(ids: list[str]) -> tuple[float, list[str]]:
        text = "".join(sources[i] for i in ids)
        missing = sorted(str(n) for n in nums - _numbers(text))
        return _coverage(content, text), missing

    # 對每個檢索段落各算一次，找出內容最可能出自哪一段
    best_id, best_cov, best_missing = None, 0.0, sorted(str(n) for n in nums)
    for pid in sources:
        cov, missing = score([pid])
        if (not missing, cov) > (not best_missing, best_cov):
            best_id, best_cov, best_missing = pid, cov, missing
    sc.best_source, sc.best_coverage = best_id, round(best_cov, 2)
    best_ok = best_cov >= SUPPORT_THRESHOLD and not best_missing

    if valid:
        cov, missing = score(valid)
        sc.coverage, sc.missing_numbers = round(cov, 2), missing
        if cov >= SUPPORT_THRESHOLD and not missing:
            sc.status = "supported"
        elif best_ok:
            sc.status = "wrong_source"  # 內容在別的檢索段落裡，出處標錯
        else:
            sc.status = "unsupported"
    else:
        sc.missing_numbers = best_missing
        if best_ok:
            sc.status = "uncited"  # 沒標出處，但內容找得到
        else:
            sc.status = "bad_id_only" if sc.bad_ids else "unsupported"
    if advice and sc.status in ("unsupported", "bad_id_only"):
        sc.status = "exempt"
    return sc


def check_evidence(answer: str, sources: dict[str, str]) -> EvidenceReport:
    """sources：這次檢索到的 {段落id: 原文}。"""
    sentences = [check_sentence(s, sources) for s in split_sentences(answer)]
    content = [s for s in sentences if s.status != "exempt"]
    if not content:
        return EvidenceReport("refusal", sentences)
    bad = [s for s in content if s.status in ("unsupported", "bad_id_only")]
    if not bad:
        verdict = "pass"
    elif len(bad) == len(content):
        verdict = "fail"
    else:
        verdict = "partial"
    return EvidenceReport(verdict, sentences)


def _short(text: str, n: int = 20) -> str:
    t = _CITE.sub("", text).strip()
    return t if len(t) <= n else t[:n] + "…"


def apply(answer: str, sources: dict[str, str]) -> tuple[str, EvidenceReport, str]:
    """檢查並修正回答。回傳 (最後的回答, 報告, 給 trace 的說明)。

    - 不在檢索結果裡的出處 id 從回答中拿掉（家長看到也查不到）。
    - fail：整個回答換成 FALLBACK_ANSWER。
    - partial：保留回答，trace 列出找不到支持的句子。
    """
    report = check_evidence(answer, sources)

    bad_ids = {pid for s in report.sentences for pid in s.bad_ids}
    if bad_ids:
        def _drop(m: re.Match) -> str:
            keep = [p.strip() for p in re.split(r"[,，、;；]", m.group(1)) if p.strip() not in bad_ids]
            return f"[{', '.join(keep)}]" if keep else ""
        answer = _CITE.sub(_drop, answer)

    parts = []
    if (n := report.count("supported")):
        parts.append(f"{n} 句有出處支持")
    for s in report.sentences:
        if s.status == "wrong_source":
            parts.append(f"「{_short(s.text)}」出處標成 {'/'.join(s.cited)}，內容出自 {s.best_source}")
        elif s.status == "uncited":
            parts.append(f"「{_short(s.text)}」沒標出處，內容出自 {s.best_source}")
        elif s.status in ("unsupported", "bad_id_only"):
            why = f"數字 {'、'.join(s.missing_numbers)} 不在段落裡" if s.missing_numbers else f"重疊率 {max(s.coverage, s.best_coverage):.0%}"
            parts.append(f"「{_short(s.text)}」教材找不到（{why}）")
    if bad_ids:
        parts.append(f"移除不存在的出處 {'、'.join(sorted(bad_ids))}")

    if report.verdict == "fail":
        answer = FALLBACK_ANSWER
        action = "沒有任何一句找得到支持，改為建議聯絡導師"
    elif report.verdict == "partial":
        action = "保留回答"
    elif report.verdict == "refusal":
        action = "回答為不知道或聯絡導師，不需出處"
    else:
        action = "通過"
    detail = f"evidence 檢查：{report.verdict}" + (f"（{'；'.join(parts)}）" if parts else "") + f" → {action}"
    return answer, report, detail
