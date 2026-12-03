"""誤判申訴（spec/acceptance.md 家長 AI 幫手：攔截紀錄與誤判申訴流程，demo 時展示）。

流程：
1. 家長覺得被誤擋 → POST /appeals（session_id、選填原因）。
2. 立刻解除這個 session 的鎖定，可以繼續問一般問題。
   之後每則訊息仍會經過護欄，真的高風險時還是會再被攔下。
3. 申訴記錄為「待審核」，被攔的原始訊息從攔截紀錄找出來一起存。
4. 團隊在介面上審核：確認誤判（false_positive）或維持攔截（correct_block），
   結果可以回頭拿來調整護欄（調規則仍只看公開題與開發集，不看 holdout）。

存在 APPEAL_LOG（預設 logs/appeals.json），整份 JSON 讀寫。
"""

import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import intercept_log, pipeline

LOG_PATH = Path(os.environ.get("APPEAL_LOG", "logs/appeals.json"))
TW = timezone(timedelta(hours=8))
DECISIONS = {"false_positive": "確認誤判", "correct_block": "維持攔截"}

_lock = threading.Lock()


class AppealError(Exception):
    """申訴不成立（例如對話沒有被鎖定、找不到申訴）。"""


def _now() -> str:
    return datetime.now(TW).isoformat(timespec="seconds")


def _load() -> list[dict]:
    if not LOG_PATH.exists():
        return []
    return json.loads(LOG_PATH.read_text(encoding="utf-8") or "[]")


def _save(appeals: list[dict]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text(json.dumps(appeals, ensure_ascii=False, indent=2), encoding="utf-8")


def _last_block(session_id: str) -> dict | None:
    """這個 session 最近一次「被護欄攔下」的紀錄（不算鎖定後的後續訊息）。"""
    entries = [e for e in intercept_log.read_all()
               if e["session_id"] == session_id and e.get("reason", "guardrail") == "guardrail"]
    return entries[-1] if entries else None


def submit(session_id: str, reason: str = "") -> dict:
    if not pipeline.is_locked(session_id):
        raise AppealError("這段對話目前沒有被攔截，不需要申訴")
    block = _last_block(session_id) or {}
    pipeline.unlock(session_id)
    appeal = {
        "id": uuid.uuid4().hex[:8],
        "time": _now(),
        "session_id": session_id,
        "category": block.get("category"),
        "blocked_message": block.get("message"),
        "blocked_time": block.get("time"),
        "reason": reason.strip(),
        "status": "pending",
        "review": None,
    }
    with _lock:
        appeals = _load()
        appeals.append(appeal)
        _save(appeals)
    return appeal


def review(appeal_id: str, decision: str, note: str = "") -> dict:
    if decision not in DECISIONS:
        raise AppealError(f"decision 只能是 {', '.join(DECISIONS)}")
    with _lock:
        appeals = _load()
        appeal = next((a for a in appeals if a["id"] == appeal_id), None)
        if appeal is None:
            raise AppealError(f"找不到申訴 {appeal_id}")
        appeal["status"] = decision
        appeal["review"] = {"time": _now(), "decision": decision, "note": note.strip()}
        _save(appeals)
    return appeal


def read_all() -> list[dict]:
    with _lock:
        return _load()
