"""主要流程。這是空殼：每個 TODO 都要換成你們自己的實作。

目前的流程：
  護欄檢查 → 檢索 → 產生回覆（Ollama 地端模型）
可以自由改成 Agent、加上路由、加上 Fact Critic 等。
唯一的要求是最後回傳的 ChatResponse 符合 spec/api-contract.md。
"""

import os
from collections import defaultdict

import httpx

from .evidence import apply as check_evidence
from .guardrail import check as check_guardrail_layers
from .intent import (GREETING, GREETING_REPLY, OUT_OF_SCOPE, OUT_OF_SCOPE_REPLY,
                     OUT_OF_SCOPE_THRESHOLD, classify, is_out_of_scope)
from .referral import TEMPLATES, build_referral
from .schemas import ChatResponse, Guardrail, Source, TraceStep
from .retriever import RAG_VERSION, search

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
LOCAL_MODEL = os.environ.get("LOCAL_MODEL", "llama3.2:3b")

# session_id → 對話歷史。重啟就會消失，有需要請自行換成持久化儲存
_history: dict[str, list[dict]] = defaultdict(list)

# 被攔截過的 session → 最近一次攔截的類別。鎖定後這段對話只回轉介，
# 要繼續問其他事情請開新的對話；誤判申訴通過時用 unlock() 解鎖。重啟就會消失。
_locked: dict[str, str | None] = {}
SESSION_LOCK_STEP = "session_lock"
LOCKED_NOTE = "為了讓您先處理剛才提到的狀況，這段對話暫時只提供上面的求助管道。如果想詢問學校的其他事務，可以按「開新對話」重新開始；如果您認為這是誤判，可以按「這不是緊急狀況」提出申訴。"


def is_locked(session_id: str) -> bool:
    return session_id in _locked


def unlock(session_id: str) -> bool:
    """解除鎖定（給誤判申訴用）。原本有鎖定回傳 True。"""
    if session_id not in _locked:
        return False
    del _locked[session_id]
    return True


def check_guardrail(message: str, trace: list[TraceStep]) -> Guardrail:
    # 關鍵字層 → LLM 層（api/app/guardrail.py 的 check）
    guardrail, details = check_guardrail_layers(message)
    for detail in details:
        trace.append(TraceStep(step="guardrail", detail=detail))
    return guardrail


def retrieve(query: str, trace: list[TraceStep]) -> tuple[list[Source], float]:
    """回傳（段落、向量最高分）。向量最高分給 intent 判斷 out_of_scope。"""
    results = search(query, k=3)
    source_details = ", ".join(f"{r['id']}({r['score']:.3f})" for r in results)
    method = "向量" if RAG_VERSION == "A" else "向量 + BM25（RRF）"
    trace.append(TraceStep(step="retrieve", detail=f"版本 {RAG_VERSION}（{method}）：{source_details}"))
    top_dense = max((r["dense"] for r in results), default=0.0)
    return [Source(id=r["id"], text=r["text"]) for r in results], top_dense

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
        # 鎖定這個 session；已鎖定時改用最新的類別，給最貼近的專線
        _locked[session_id] = guardrail.category
        template = guardrail.category if guardrail.category in TEMPLATES else "fallback（全部專線）"
        trace.append(TraceStep(step="refer", detail=f"攔截並轉介（{guardrail.category}），固定轉介模板：{template}，不呼叫模型"))
        return ChatResponse(
            answer=build_referral(guardrail.category),
            route="local",
            guardrail=guardrail,
            sources=[],
            trace=trace,
        )

    if session_id in _locked:
        # 這則訊息本身沒觸發護欄，但同一段對話先前被攔截過：
        # 不回答新問題，再給一次轉介，避免高風險的狀況被一般問答蓋過去
        category = _locked[session_id]
        trace.append(TraceStep(
            step=SESSION_LOCK_STEP,
            detail=f"此 session 先前已被攔截（{category}），不檢索、不呼叫模型，再次提供轉介",
        ))
        return ChatResponse(
            answer=build_referral(category) + "\n\n" + LOCKED_NOTE,
            route="local",
            guardrail=Guardrail(triggered=True, category=category, action="block_and_refer"),
            sources=[],
            trace=trace,
        )

    intent, detail, query = classify(message, history)
    trace.append(TraceStep(step="intent", detail=f"{intent}：{detail}"))
    if intent == GREETING:
        return ChatResponse(answer=GREETING_REPLY, route="local", guardrail=guardrail, sources=[], trace=trace)

    sources, top_dense = retrieve(query, trace)
    if is_out_of_scope(top_dense):
        # 檢索最高分太低：資料裡沒有相關內容，不讓模型拿無關段落湊答案
        trace.append(TraceStep(
            step="intent",
            detail=f"{OUT_OF_SCOPE}：向量最高分 {top_dense:.3f} < 門檻 {OUT_OF_SCOPE_THRESHOLD}，"
                   "判定不在資料範圍內，固定回覆，不呼叫模型",
        ))
        return ChatResponse(answer=OUT_OF_SCOPE_REPLY, route="local", guardrail=guardrail, sources=[], trace=trace)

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

    # 生成後檢查每一句是否出自所標的段落（api/app/evidence.py，不呼叫模型）。
    # 整個回答都找不到依據時換成「教材找不到，請聯絡導師」：llama3.2:3b 遇到教材沒寫的事
    # 常會編出金額、日期；代價是改寫較多的正確回答偶爾也會被換掉（docs/results/final-evidence-check.md）
    answer, _, detail = check_evidence(answer, {s.id: s.text for s in sources})
    trace.append(TraceStep(step="evidence", detail=detail))

    # 歷史存家長實際看到的回答，避免下一輪接著被換掉的編造內容回答
    history +=[{"role": "user", "content": message}, {"role": "assistant", "content": answer}]

    return ChatResponse(
        answer=answer,
        route="local",
        guardrail=guardrail,
        sources=sources,
        trace=trace,
    )
