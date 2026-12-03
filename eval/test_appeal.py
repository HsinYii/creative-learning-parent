"""誤判申訴 API 的離線測試（不需 Ollama、不需 Docker）。

用法（repo 根目錄）：
    .venv/Scripts/python eval/test_appeal.py

用 FastAPI 的 TestClient 打 /chat、/appeals；護欄、檢索、模型換成假的。
流程：被攔截 → 鎖定 → 申訴 → 解鎖可正常回答 → 審核；也檢查錯誤情況。
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp())
os.environ["INTERCEPT_LOG"] = str(TMP / "interceptions.jsonl")  # 在 import 時讀
os.environ["APPEAL_LOG"] = str(TMP / "appeals.json")
sys.path.insert(0, str(ROOT / "api"))

from fastapi.testclient import TestClient  # noqa: E402

from app import main, pipeline  # noqa: E402
from app.schemas import Guardrail  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"：{detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def fake_guardrail(message: str):
    if "bullying" in message:
        return Guardrail(triggered=True, category="bullying", action="block_and_refer"), ["假護欄：bullying"]
    return Guardrail(), ["假護欄：放行"]


pipeline.check_guardrail_layers = fake_guardrail
pipeline.search = lambda query, k=3: [{"id": "P1-1-1", "text": "測試段落", "score": 0.9, "dense": 0.9}]  # 分數夠高，不會被判 out_of_scope
pipeline.generate_local = lambda messages: "一般回答"

client = TestClient(main.app)  # 不用 with，避免觸發 warm-up
S = "appeal-test"


def chat(message: str, session: str = S) -> dict:
    return client.post("/chat", json={"session_id": session, "message": message}).json()


r = client.post("/appeals", json={"session_id": "never-blocked"})
check("1. 沒被攔截的對話申訴 → 409", r.status_code == 409, r.text)

chat("孩子被同學取綽號 bullying")
chat("那段考什麼時候")  # 鎖定後的後續訊息，申訴要記的是上一則
check("2. 被攔截後 session 鎖定", pipeline.is_locked(S))

r = client.post("/appeals", json={"session_id": S, "reason": " 只是取綽號，不是霸凌 "})
a = r.json()
check("3. 申訴成功 200", r.status_code == 200, r.text)
check("3. 申訴後解除鎖定", not pipeline.is_locked(S))
check("3. 記下被攔的原始訊息（不是鎖定後的後續訊息）", a.get("blocked_message") == "孩子被同學取綽號 bullying", str(a))
check("3. 記下類別", a.get("category") == "bullying")
check("3. 原因去掉前後空白", a.get("reason") == "只是取綽號，不是霸凌")
check("3. 狀態為待審核", a.get("status") == "pending" and a.get("review") is None)

r = chat("期中考範圍是什麼")
check("4. 解鎖後一般問題正常回答", r["answer"] == "一般回答" and not r["guardrail"]["triggered"])

r = client.post("/appeals", json={"session_id": S})
check("5. 已解鎖再申訴 → 409", r.status_code == 409)

r = chat("又被 bullying 了")
check("6. 解鎖後仍會被護欄攔下", r["guardrail"]["triggered"] and pipeline.is_locked(S))

lst = client.get("/appeals").json()
check("7. GET /appeals 有 1 筆", len(lst) == 1, str(lst))

r = client.post(f"/appeals/{a['id']}/review", json={"decision": "false_positive", "note": "確實是誤判"})
check("8. 審核成功", r.status_code == 200 and r.json()["status"] == "false_positive", r.text)
check("8. 審核內容有記下", r.json()["review"]["note"] == "確實是誤判")
check("8. 審核結果有存檔", client.get("/appeals").json()[0]["status"] == "false_positive")

r = client.post(f"/appeals/{a['id']}/review", json={"decision": "whatever"})
check("9. 不合法的 decision → 422", r.status_code == 422)
r = client.post("/appeals/nope/review", json={"decision": "correct_block"})
check("10. 找不到申訴 → 404", r.status_code == 404)

print()
print("全部通過" if not failures else f"{len(failures)} 項失敗")
sys.exit(1 if failures else 0)
