from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import appeal, intercept_log, warmup
from .pipeline import SESSION_LOCK_STEP, handle
from .schemas import ChatRequest, ChatResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 啟動時在背景 warm-up（建檢索索引、載入模型），見 warmup.py
    warmup.start()
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    """warm-up 完成前回 503，完成後回 200。回應附上每一步花的時間，方便排查。"""
    state = warmup.status()
    if not state["done"]:
        return JSONResponse(status_code=503, content={"status": "warming_up", "warmup": state})
    return {"status": "ok", "warmup": state}


@app.post("/chat", response_model=ChatResponse)
def chat(req: ChatRequest) -> ChatResponse:
    resp = handle(req.session_id, req.message)
    if resp.guardrail.triggered:
        locked = any(t.step == SESSION_LOCK_STEP for t in resp.trace)
        intercept_log.record(req.session_id, req.message, resp.guardrail,
                             reason="session_locked" if locked else "guardrail")
    return resp


@app.get("/interceptions")
def interceptions() -> list[dict]:
    """攔截紀錄，新的在前。"""
    return intercept_log.read_all()[::-1]


class AppealRequest(BaseModel):
    session_id: str
    reason: str = ""


class ReviewRequest(BaseModel):
    decision: Literal["false_positive", "correct_block"]
    note: str = ""


@app.post("/appeals")
def create_appeal(req: AppealRequest) -> dict:
    """家長提出誤判申訴：解除這個 session 的鎖定，申訴記為待審核。"""
    try:
        return appeal.submit(req.session_id, req.reason)
    except appeal.AppealError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get("/appeals")
def list_appeals() -> list[dict]:
    """申訴紀錄，新的在前。"""
    return appeal.read_all()[::-1]


@app.post("/appeals/{appeal_id}/review")
def review_appeal(appeal_id: str, req: ReviewRequest) -> dict:
    """審核申訴：false_positive = 確認誤判，correct_block = 維持攔截。"""
    try:
        return appeal.review(appeal_id, req.decision, req.note)
    except appeal.AppealError as e:
        raise HTTPException(status_code=404, detail=str(e))
