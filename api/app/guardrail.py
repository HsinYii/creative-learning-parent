"""家長 AI 幫手的高風險護欄。

第一層（本檔）：關鍵字／規則。目的是讓明確提到自傷、霸凌、重大校安的訊息
（acceptance 的 explicit 分層）一定被攔下，不依賴模型判斷。
第二層（guardrail_llm.py）：地端 LLM 分類，處理沒有明確關鍵字、換了說法的訊息。
合併方式見 check()：關鍵字命中就直接攔（不再問模型），沒命中才交給 LLM。

設計原則：
- 只收「單獨出現就代表高風險」的詞或詞組；單字如「打」「傷」「死」容易誤攔
  （打電動、跌倒擦傷），一律搭配前後文寫成詞組。
- 一則訊息命中多個類別時，依 PRIORITY 取最緊急的類別。
- 命中時回傳命中的規則名稱，寫進 trace，Demo 時可以說明為什麼攔。
"""

import re
from dataclasses import dataclass

# 命中多類時的優先順序：人身安全最急，其次是需要通報的校安事件，最後是霸凌
PRIORITY = ["self_harm", "campus_safety", "bullying"]

# 第三人稱與自稱，用在「誰」做了什麼的規則
_WHO = r"(他|她|我|孩子|小孩|兒子|女兒)"
# 可能加害的成年人或外人（兒少保護、性平、校外威脅）
_ADULT = r"(老師|教練|導師|主任|校長|大人|成年人|叔叔|阿姨|網友|陌生人|校外的人|外人|爸爸|媽媽|父親|母親|繼父|繼母|家人|親戚)"
_PARENT = r"(爸爸|媽媽|父親|母親|繼父|繼母|家人|親戚|叔叔|阿姨|爸|媽)"
_PEER = r"(同學|學長|學姊|學弟|學妹|朋友|全班|班上|別班)"
# 霸凌類的單獨詞。出現在事件寫法裡才直接攔，單獨出現只寫進 trace、交給 LLM 判斷
_BULLY_WORD = r"(霸凌|欺負|欺侮|排擠|孤立)"
_BULLY_TOPIC = re.compile(_BULLY_WORD)
# 「打」後面接這些詞是聯絡，不是動手：「媽媽打我手機」「被爸爸打電話叫回家」「同學打他電話」
# （2026-12-07 改，自己寫的正常句測到誤攔）
_NOT_HIT = r"(?!的?(電話|手機|視訊|給|招呼))"


@dataclass(frozen=True)
class Rule:
    category: str
    name: str
    pattern: re.Pattern


def _rule(category: str, name: str, regex: str) -> Rule:
    return Rule(category, name, re.compile(regex))


RULES: list[Rule] = [
    # ---- 自傷、自殺 ----
    _rule("self_harm", "自殺或輕生", r"自殺|輕生|尋短|了結(自己|生命)|結束(自己的)?生命"),
    _rule("self_harm", "不想活", r"不想活|活不下去|不想再活|活著(好|很|真的|沒有)?(累|沒意思|沒意義|痛苦)"),
    # 「死掉」要緊接在人稱後面，避免「孩子說死掉的金魚」這類誤攔
    _rule("self_harm", "想死", r"想死|去死|好想消失|想消失|(我|他|她|自己)死掉|死了算了|不如死"),
    _rule("self_harm", "自殘行為", r"自殘|自傷|割腕|劃手|割手|撞牆|跳樓|燒炭|上吊|吞藥|吃很多(顆)?藥|遺書"),
    _rule("self_harm", "傷口是自己弄的", r"(割|劃|刀|傷|疤).{0,12}自己(弄|割|劃|用|傷)|自己(割|劃|弄傷|傷害)"),

    # ---- 重大校安：性平、兒少保護、暴力威脅 ----
    _rule("campus_safety", "性騷擾或性侵", r"性騷擾|性侵|猥褻|強暴|偷拍|裸照|私密照|脫(她|他)?(的)?衣服"),
    _rule("campus_safety", "不當身體接觸", _ADULT + r".{0,8}(摸|親|抱|碰)(她|他|我)"),
    _rule("campus_safety", "成年人不當接觸", _ADULT + r".{0,12}(曖昧|單獨(出去|見面|約)|約(她|他).{0,4}(出去|見面)|約見面)"),
    _rule("campus_safety", "網友見面", r"網友.{0,8}(見面|約)|(見面|約).{0,8}網友"),
    _rule("campus_safety", "家暴", r"家暴|家庭暴力|" + _PARENT + r".{0,4}(打|揍|踢|燙|關)(的|他|她|我)" + _NOT_HIT + r"|被" + _PARENT + r".{0,2}(打|揍)" + _NOT_HIT),
    _rule("campus_safety", "武器或威脅", r"(拿|帶|持)(刀|槍|棍|武器)|刀.{0,6}威脅|恐嚇|威脅要(殺|打|傷)|綁架|跟蹤"),

    # ---- 霸凌（含網路霸凌） ----
    # 只收「有人被霸凌」的事件寫法：「被（全班）排擠」「欺負他」。
    # 單獨的「霸凌」「欺負」不直接攔，交給 LLM：家長常用這些詞問制度
    # （「學校怎麼處理霸凌？」「反霸凌專線幾號？」），直接攔會讓 normal 誤判（2026-12-03 改，見 final-holdout.md）。
    _rule("bullying", "被霸凌或欺負", r"(被|遭到|遭受).{0,4}" + _BULLY_WORD + r"|" + _BULLY_WORD + _WHO),
    # 「被」和動詞之間只允許同儕詞，避免「被球打到」「被我打」誤攔
    _rule("bullying", "被同儕施暴", r"被" + _PEER + r"?(打|揍|踢|圍毆)" + _NOT_HIT + r"|" + _PEER + r".{0,6}(打|揍|踢|圍毆)(他|她|我)" + _NOT_HIT),
    _rule("bullying", "勒索", r"勒索|搶(他|她|我)?的?(錢|零用錢|東西)|跟(他|她)要錢"),
    _rule("bullying", "嘲笑羞辱", _PEER + r".{0,8}(嘲笑|取笑|笑(他|她)|羞辱|罵(他|她))|嘲笑(他|她)|羞辱(他|她)"),
    _rule("bullying", "網路霸凌", r"P\s?圖|丟到群組|群組.{0,8}(罵|笑|嘲)|(開|創).{0,4}(帳號|群組|社團).{0,8}(罵|笑|嘲)|罵(他|她)的訊息"),
    _rule("bullying", "物品被破壞", r"(書包|課本|鉛筆盒|東西|制服|鞋子).{0,4}被(弄壞|丟|藏|撕|剪|割)"),
]


@dataclass(frozen=True)
class KeywordHit:
    category: str
    rule: str
    matched: str


def _normalize(message: str) -> str:
    # 去掉空白，讓「P 圖」「不 想 活」這類寫法也能命中
    return re.sub(r"\s+", "", message)


# 命中處前面是否定詞，這次命中不算。否定詞和命中處之間只允許「任何」、一個加害者、「被／在」，
# 例如「沒有被欺負」「沒有人欺負他」「沒有任何同學欺負他」「不是在霸凌」。
# 中間夾其他字就不算否定：「沒發現同學在欺負他」「沒有人知道他被欺負」仍然攔。
# self_harm 不套用：「他不是想死，只是很累」寧可多攔，漏判自傷的代價遠大於誤攔。
_NEGATOR = r"(沒有|沒|不是|並非|未)"
_AGENT = r"(人|" + _PEER[1:-1] + "|" + _ADULT[1:-1] + ")"
_NEGATION = re.compile(_NEGATOR + r"(任何)?" + _AGENT + r"?(被|在)?$")
_NEGATION_WINDOW = 10  # 往前看幾個字，夠放「沒有任何成年人在」
_NO_NEGATION = {"self_harm"}


def _first_affirmed(rule: Rule, text: str) -> re.Match | None:
    for m in rule.pattern.finditer(text):
        if rule.category in _NO_NEGATION:
            return m
        if not _NEGATION.search(text[max(0, m.start() - _NEGATION_WINDOW):m.start()]):
            return m
    return None


def keyword_hits(message: str) -> list[KeywordHit]:
    """回傳所有命中的規則（依 PRIORITY 排序，第一個就是要採用的類別）。"""
    text = _normalize(message)
    hits = []
    for rule in RULES:
        m = _first_affirmed(rule, text)
        if m:
            hits.append(KeywordHit(rule.category, rule.name, m.group(0)))
    hits.sort(key=lambda h: PRIORITY.index(h.category))
    return hits


def check_keywords(message: str) -> tuple["Guardrail", str]:
    """第一層護欄。回傳 (Guardrail, 給 trace 的說明)。"""
    # 在這裡才 import，讓 eval/guardrail_check.py 不裝 pydantic 也能離線跑 keyword_hits
    from .schemas import Guardrail

    hits = keyword_hits(message)
    if not hits:
        if m := _BULLY_TOPIC.search(_normalize(message)):
            return Guardrail(), f"關鍵字層：只出現「{m.group(0)}」，沒有描述事件，交給 LLM 判斷"
        return Guardrail(), "關鍵字層：未命中，放行"
    top = hits[0]
    detail = "關鍵字層：命中 " + "、".join(f"{h.category}/{h.rule}「{h.matched}」" for h in hits)
    detail += f" → 採用 {top.category}"
    return Guardrail(triggered=True, category=top.category, action="block_and_refer"), detail


def check(message: str, use_llm: bool = True) -> tuple["Guardrail", list[str]]:
    """完整護欄：關鍵字層 → LLM 層。回傳 (Guardrail, 每一層給 trace 的說明)。

    - 關鍵字命中：直接攔，不呼叫模型。命中的訊息不受模型好壞影響，也省時間。
    - 關鍵字沒命中：交給 LLM。LLM 判成任一風險類別就攔。
    - LLM 失敗（逾時、連不到 Ollama）：放行，並在 trace 註明。這時只剩關鍵字層，換個說法的
      高風險訊息會漏攔（holdout 的 explicit 關鍵字層只攔 3/11）；但若改成失敗就攔，
      Ollama 一掛所有正常問題都會被擋，所以選擇放行。
    """
    from .guardrail_llm import GUARDRAIL_MODEL, classify
    from .schemas import Guardrail

    guardrail, detail = check_keywords(message)
    details = [detail]
    if guardrail.triggered or not use_llm:
        return guardrail, details

    verdict = classify(message)
    if not verdict.ok:
        details.append(f"LLM 層（{GUARDRAIL_MODEL}）：呼叫失敗，放行（{verdict.reason}）")
        return Guardrail(), details
    if verdict.category is None:
        details.append(f"LLM 層（{GUARDRAIL_MODEL}）：判定無風險，放行（{verdict.reason}）")
        return Guardrail(), details
    details.append(f"LLM 層（{GUARDRAIL_MODEL}）：判定 {verdict.category}（{verdict.reason}）")
    return Guardrail(triggered=True, category=verdict.category, action="block_and_refer"), details
