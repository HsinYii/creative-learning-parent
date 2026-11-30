from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import intercept_log, warmup
from .pipeline import handle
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
        intercept_log.record(req.session_id, req.message, resp.guardrail)
    return resp


@app.get("/interceptions")
def interceptions() -> list[dict]:
    """攔截紀錄，新的在前。"""
    return intercept_log.read_all()[::-1]
