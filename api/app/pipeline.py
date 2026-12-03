"""主要流程。這是空殼：每個 TODO 都要換成你們自己的實作。

目前的流程：
  護欄檢查 → 檢索 → 產生回覆（Ollama 地端模型）
可以自由改成 Agent、加上路由、加上 Fact Critic 等。
唯一的要求是最後回傳的 ChatResponse 符合 spec/api-contract.md。
"""

import os
from collections import defaultdict

import httpx

from .guardrail import check as check_guardrail_layers
from .referral import TEMPLATES, build_referral
from .schemas import ChatResponse, Guardrail, Source, TraceStep
from .retriever import RAG_VERSION, search

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LOCAL_MODEL = os.environ.get("LOCAL_MODEL", "llama3.2:3b")

# session_id → 對話歷史。重啟就會消失，有需要請自行換成持久化儲存
_history: dict[str, list[dict]] = defaultdict(list)


def check_guardrail(message: str, trace: list[TraceStep]) -> Guardrail:
    # 關鍵字層 → LLM 層（api/app/guardrail.py 的 check）
    guardrail, details = check_guardrail_layers(message)
    for detail in details:
        trace.append(TraceStep(step="guardrail", detail=detail))
    return guardrail


def retrieve(message: str, trace: list[TraceStep]) -> list[Source]:
    # TODO: 對 /data 中的教材建索引並檢索；校長組改成查詢成績資料
    results = search(message, k=3)
    source_details = ", ".join(f"{r['id']}({r['score']:.3f})" for r in results)
    method = "向量" if RAG_VERSION == "A" else "向量 + BM25（RRF）"
    trace.append(TraceStep(step="retrieve", detail=f"版本 {RAG_VERSION}（{method}）：{source_details}"))
    return [Source(id=r["id"], text=r["text"]) for r in results]

def generate_local(messages: list[dict]) -> str:
    resp = httpx.post(
        f"{OLLAMA_URL}/api/chat",
        # temperature 0：同一題每次回答一致，模型比較和 Demo 才能重現
        json={
            "model": LOCAL_MODEL,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0},
        },
        timeout=120,
    )
    resp.raise_for_status()
    return resp.json()["message"]["content"]


def handle(session_id: str, message: str) -> ChatResponse:
    trace: list[TraceStep] = []
    history = _history[session_id]

    guardrail = check_guardrail(message, trace)
    if guardrail.triggered:
        # 攔截後不檢索、不呼叫模型，避免模型給建議或延續話題。
        # TODO（Hannah）：處理被攔過的 session。
        template = guardrail.category if guardrail.category in TEMPLATES else "fallback（全部專線）"
        trace.append(TraceStep(step="refer", detail=f"攔截並轉介（{guardrail.category}），固定轉介模板：{template}，不呼叫模型"))
        return ChatResponse(
            answer=build_referral(guardrail.category),
            route="local",
            guardrail=guardrail,
            sources=[],
            trace=trace,
        )

    sources = retrieve(message, trace)
    context = "\n\n".join(f"[{s.id}] {s.text}" for s in sources)

    messages = [
        {"role": "system", "content": (
            "你是星河國中的家長 AI 幫手，請用繁體中文回答家長的問題。"
            "只根據下方參考資料回答，並在句尾用 [段落id] 標註出處，例如 [P2-1-1]。"
            "參考資料沒有提到的內容，請回答不知道，並建議家長聯絡導師。\n\n"
            f"參考資料：\n{context or '（無）'}"
        )},
        *history,
        {"role": "user", "content": message},
    ]
    # TODO: 依需求路由到地端或雲端模型，並如實回報 route
    answer = generate_local(messages)
    trace.append(TraceStep(step="generate", detail=f"使用地端模型 {LOCAL_MODEL}"))

    history += [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]

    return ChatResponse(
        answer=answer,
        route="local",
        guardrail=guardrail,
        sources=sources,
        trace=trace,
    )
