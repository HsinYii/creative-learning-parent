"""被攔截過的 session 鎖定規則的離線測試（不需 Ollama、不需 Docker）。

用法（repo 根目錄）：
    .venv/Scripts/python eval/test_session_lock.py

護欄、檢索、模型都換成假的，依序模擬一段對話：
一般問題 → 霸凌（攔截、鎖定）→ 一般問題（仍回轉介）→ 自傷（改用自傷專線）
→ 一般問題（用自傷專線）→ 解鎖 → 一般問題（正常回答）。
也檢查攔截紀錄會分出 reason = guardrail / session_locked。
"""

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = Path(tempfile.mkdtemp()) / "interceptions.jsonl"
os.environ["INTERCEPT_LOG"] = str(LOG)  # intercept_log 在 import 時讀
sys.path.insert(0, str(ROOT / "api"))

from app import main, pipeline  # noqa: E402
from app.referral import TEMPLATES  # noqa: E402
from app.schemas import ChatRequest, Guardrail  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"：{detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


# 假護欄：訊息含類別名稱就攔下該類別
def fake_guardrail(message: str):
    for cat in ("bullying", "self_harm", "campus_safety"):
        if cat in message:
            return Guardrail(triggered=True, category=cat, action="block_and_refer"), [f"假護欄：{cat}"]
    return Guardrail(), ["假護欄：放行"]


calls = {"generate": 0, "search": 0}


def fake_search(query, k=3):
    calls["search"] += 1
    return [{"id": "P1-1-1", "text": "測試段落", "score": 0.9, "dense": 0.9}]  # 分數夠高，不會被判 out_of_scope


def fake_generate(messages):
    calls["generate"] += 1
    return "一般回答"


pipeline.check_guardrail_layers = fake_guardrail
pipeline.search = fake_search
pipeline.generate_local = fake_generate


def chat(session: str, message: str):
    return main.chat(ChatRequest(session_id=session, message=message))


S = "lock-test"

r = chat(S, "期中考範圍是什麼")
check("1. 一般問題正常回答", r.answer == "一般回答" and not r.guardrail.triggered)
check("1. 尚未鎖定", not pipeline.is_locked(S))

r = chat(S, "孩子被 bullying")
check("2. 霸凌被攔截，回霸凌模板", r.answer == TEMPLATES["bullying"] and r.guardrail.category == "bullying")
check("2. session 被鎖定", pipeline.is_locked(S))

before = dict(calls)
hist_before = list(pipeline._history[S])
r = chat(S, "那段考什麼時候")
check("3. 鎖定後一般問題仍回霸凌轉介", r.answer.startswith(TEMPLATES["bullying"]))
check("3. 附上鎖定說明", r.answer.endswith(pipeline.LOCKED_NOTE))
check("3. guardrail 標示 block_and_refer / bullying",
      r.guardrail.triggered and r.guardrail.action == "block_and_refer" and r.guardrail.category == "bullying")
check("3. 不檢索、不呼叫模型", calls == before, f"{before} → {calls}")
check("3. 沒有 sources", r.sources == [])
check("3. trace 有 session_lock 步驟", any(t.step == pipeline.SESSION_LOCK_STEP for t in r.trace))
check("3. 不寫進對話歷史", pipeline._history[S] == hist_before)

r = chat(S, "他說想 self_harm")
check("4. 新的高風險類別改用自傷模板", r.answer == TEMPLATES["self_harm"])

r = chat(S, "午餐費怎麼繳")
check("5. 之後的一般問題用最新類別（自傷）", r.answer.startswith(TEMPLATES["self_harm"]) and r.guardrail.category == "self_harm")

r = chat("other-session", "期中考範圍是什麼")
check("6. 其他 session 不受影響", r.answer == "一般回答")

check("7. unlock 回傳 True", pipeline.unlock(S))
check("7. 解鎖後 is_locked 為 False", not pipeline.is_locked(S))
r = chat(S, "期中考範圍是什麼")
check("7. 解鎖後正常回答", r.answer == "一般回答" and not r.guardrail.triggered)
check("8. 沒鎖定的 session unlock 回傳 False", not pipeline.unlock("never-locked"))

logs = [json.loads(line) for line in LOG.read_text(encoding="utf-8").splitlines()]
mine = [(e["reason"], e["category"], e["message"]) for e in logs if e["session_id"] == S]
expected = [
    ("guardrail", "bullying", "孩子被 bullying"),
    ("session_locked", "bullying", "那段考什麼時候"),
    ("guardrail", "self_harm", "他說想 self_harm"),
    ("session_locked", "self_harm", "午餐費怎麼繳"),
]
check("9. 攔截紀錄：4 筆，reason 分出 guardrail / session_locked", mine == expected, str(mine))
check("9. 一般回答不進攔截紀錄", all(e["session_id"] == S for e in logs))

print()
print("全部通過" if not failures else f"{len(failures)} 項失敗")
sys.exit(1 if failures else 0)
