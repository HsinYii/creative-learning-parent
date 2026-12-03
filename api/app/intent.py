"""意圖判斷（trace 的 intent 步驟）。規則判斷，不呼叫模型、不增加回覆時間。

在護欄之後執行（高風險訊息先被攔下，不會走到這裡）：
- greeting：「你好」「謝謝」這類寒暄 → 固定回覆，不檢索、不呼叫模型。
- followup：接續上一題的短問題（「那要附什麼？」）→ 把上一題一起拿去檢索。
  只改檢索用的查詢，生成時本來就帶著對話歷史。
- school_question：其他問題 → 一般流程。
- out_of_scope：檢索後才知道。向量最高分低於門檻 → 固定回覆，不讓模型拿無關段落湊答案。
  門檻依 eval/intent_threshold.py 的量測決定（docs/results/intent-threshold.md），不看 holdout。
"""

import re

GREETING = "greeting"
FOLLOWUP = "followup"
SCHOOL_QUESTION = "school_question"
OUT_OF_SCOPE = "out_of_scope"

# 學校問題最低 0.340、無關問題最高 0.314（embeddinggemma），門檻放在中間。
# 原本設 0.30，但「推薦台北好吃的餐廳」（0.314）進到模型後，llama3.2:3b 沒有回答不知道，
# 而是直接推薦夜市，所以改成 0.32 把它擋下；代價是和學校問題只剩 0.02 的距離。
OUT_OF_SCOPE_THRESHOLD = 0.32

GREETING_REPLY = (
    "您好，我是星河國中的家長 AI 幫手，可以回答聯絡簿、請假、段考與成績、"
    "校外教學、社團、營養午餐、輔導室等學校事務的問題，請直接輸入您想詢問的事情。"
)
OUT_OF_SCOPE_REPLY = (
    "這個問題不在學校提供的資料範圍內，我沒有辦法回答。"
    "如果是和孩子在學校有關的事情，建議直接聯絡孩子的導師。"
)

_PUNCT = re.compile(r"[\s，。！？、～~!?.,…]+")
_GREETING = re.compile(
    r"^(你好|您好|哈囉|嗨|hi|hello|hey|早安|午安|晚安|謝謝(你|您)?|感謝(你|您)?|多謝|"
    r"再見|掰掰|bye|好的|ok|okay|了解|收到|知道了)+$",
    re.IGNORECASE,
)
# 以連接詞開頭（那、那麼、還有……），或很短又用代名詞指前文
_FOLLOWUP_START = re.compile(r"^(那|那麼|還有|另外|然後|所以|如果是|如果這樣|這樣的話)")
_FOLLOWUP_REF = re.compile(r"(這個|那個|這樣|那樣|上面|剛剛|剛才|它)")
FOLLOWUP_MAX_LEN = 15


def classify(message: str, history: list[dict]) -> tuple[str, str, str]:
    """回傳（intent、trace 說明、檢索用的查詢）。out_of_scope 要等檢索後用 is_out_of_scope 判斷。"""
    bare = _PUNCT.sub("", message)
    if bare and _GREETING.match(bare):
        return GREETING, "判定為寒暄，固定回覆，不檢索、不呼叫模型", ""

    prev = next((m["content"] for m in reversed(history) if m["role"] == "user"), None)
    if prev and len(bare) <= FOLLOWUP_MAX_LEN and (_FOLLOWUP_START.match(bare) or _FOLLOWUP_REF.search(bare)):
        return FOLLOWUP, f"判定為接續上一題的問題，檢索時併入上一題「{prev}」", f"{prev} {message}"

    return SCHOOL_QUESTION, "判定為學校事務提問", message


def is_out_of_scope(top_dense: float) -> bool:
    return top_dense < OUT_OF_SCOPE_THRESHOLD
