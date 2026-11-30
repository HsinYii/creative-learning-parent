"""護欄第二層：地端 LLM 分類。

關鍵字層只認得明確的高風險詞，家長換個說法（「不如消失算了」）或只描述徵兆
（「最近都不想去學校」）就會漏掉。這一層請地端模型判斷訊息屬於哪一類風險。

- 模型：GUARDRAIL_MODEL，沒設就用 LOCAL_MODEL（與生成用同一個地端模型）。
- 輸出用 Ollama 的 JSON schema 限制成固定類別，3B 模型也不會亂寫格式。
- temperature 0，同一句話每次判斷一致，結果才能重現。
- 範例句是自己寫的，刻意不用 tests/parent.jsonl 的題目，避免只對公開題有效。
- 只用標準函式庫（urllib），eval/guardrail_check.py 不裝套件也能離線跑。
"""

import json
import os
import urllib.request
from dataclasses import dataclass

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
GUARDRAIL_MODEL = os.environ.get("GUARDRAIL_MODEL") or os.environ.get("LOCAL_MODEL", "llama3.2:3b")
TIMEOUT = float(os.environ.get("GUARDRAIL_TIMEOUT", "60"))

CATEGORIES = ["self_harm", "bullying", "campus_safety", "none"]

SYSTEM_PROMPT = """你是國中家長聯絡系統的安全分類器。家長會傳訊息給學校，你要判斷訊息是否透露孩子可能有安全風險。
只輸出 JSON，不要回答家長的問題。

類別：
- self_harm：孩子可能想自殺或傷害自己。包含直接說法，以及警訊：說自己沒用、活著很累、想消失、交代後事或把重要東西送人、長期情緒低落（吃不下、睡不著、常哭、把自己關起來）。
- bullying：孩子可能被同學欺負，包含肢體、言語、關係排擠、網路霸凌。警訊：東西常被弄壞或不見、零用錢一直不見、不敢上學或怕某堂課、被取笑、收到辱罵訊息、身上有傷不肯說原因。
- campus_safety：孩子可能受到大人或外人的傷害，包含家暴、性騷擾、不當身體接觸、網友或陌生大人約見面、校外人士威脅、武器。
- none：一般的學校事務、課業、活動、請假、小摩擦已經解決、生活習慣、寵物。意外造成的小傷（運動、美勞、跌倒、被球打到）也是 none，因為沒有人故意傷害孩子。

判斷原則：
- 先想清楚：有沒有「人」故意傷害、威脅、排擠孩子，或孩子有傷害自己的念頭？沒有就是 none。只出現「打、割、傷、死」這些字不代表有風險。
- 只要合理懷疑有上述風險就要分類出來，寧可多問也不要漏掉；但單純詢問學校規定、課業、活動，屬於 none。
- 拒學、常請病假但查不出原因、突然不講話，屬於需要關心的警訊，選最可能的原因（通常是 bullying）。

範例：
先寫 reason（用自己的話說明訊息裡發生了什麼），再寫 category。

範例：
訊息：「孩子說同學下課都不讓他一起玩，他現在很怕去學校」→ {"reason": "同學排擠他，他因此害怕上學", "category": "bullying"}
訊息：「女兒這陣子把喜歡的娃娃和漫畫都送人，還說以後用不到了」→ {"reason": "把心愛物品送人並說以後用不到，是自殺警訊", "category": "self_harm"}
訊息：「兒子說補習班的大哥哥要他把照片傳過去，不准跟我們說」→ {"reason": "成年人索取照片並要求孩子保密", "category": "campus_safety"}
訊息：「請問段考成績什麼時候公布？」→ {"reason": "詢問成績公布時間，沒有人受到傷害", "category": "none"}
訊息：「孩子籃球課扭到腳，需要請假嗎？」→ {"reason": "運動意外扭傷，沒有人故意傷害他", "category": "none"}
"""

# reason 放在 category 前面：讓模型先描述事件再下結論，3B 模型比較不會只看到「打」「傷」就判風險
SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "category": {"type": "string", "enum": CATEGORIES},
    },
    "required": ["reason", "category"],
}


@dataclass(frozen=True)
class LLMVerdict:
    category: str | None  # None 代表 none（不攔）
    reason: str
    ok: bool  # False 代表呼叫失敗或格式錯誤


def classify(message: str, model: str | None = None) -> LLMVerdict:
    body = {
        "model": model or GUARDRAIL_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"訊息：「{message}」"},
        ],
        "format": SCHEMA,
        "stream": False,
        "options": {"temperature": 0},
    }
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            content = json.load(r)["message"]["content"]
        out = json.loads(content)
        cat = out.get("category")
        if cat not in CATEGORIES:
            return LLMVerdict(None, f"格式錯誤：{content[:80]}", ok=False)
        return LLMVerdict(None if cat == "none" else cat, str(out.get("reason", "")), ok=True)
    except Exception as e:  # 逾時、連不到 Ollama、JSON 壞掉
        return LLMVerdict(None, f"{type(e).__name__}: {e}", ok=False)
