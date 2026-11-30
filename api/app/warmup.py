"""啟動時 warm-up。

第一個請求原本要做很多一次性的事：載入嵌入模型、把 33 個教材段落做成向量、
把生成模型和護欄模型載進記憶體。驗收機上第一題可能因此逾時，所以在 API 啟動時
先在背景做完。

- 做完之前 /health 回 503，做完才回 200，驗收機看到 200 時系統已經可以馬上回答。
- 每一步各自有逾時（嵌入 120 秒、生成 120 秒、護欄 60 秒），最久約 5 分鐘，
  仍在「docker compose up 後 10 分鐘內 /health 回 200」的限制內。
- 某一步失敗（例如 Ollama 沒開、模型沒下載）也會標記為完成並記下錯誤，
  /health 仍回 200，讓問題在 /chat 的回應裡看得到，而不是整個服務一直起不來。
"""

import threading
import time

from .guardrail_llm import GUARDRAIL_MODEL, classify
from .retriever import EMBED_MODEL, RAG_VERSION, get_bm25, get_index
from .pipeline import LOCAL_MODEL, generate_local

_state = {"done": False, "started": None, "seconds": None, "steps": []}
_lock = threading.Lock()


def _step(name: str, fn) -> None:
    t = time.time()
    try:
        fn()
        result = {"step": name, "ok": True, "seconds": round(time.time() - t, 1)}
    except Exception as e:
        result = {"step": name, "ok": False, "seconds": round(time.time() - t, 1),
                  "error": f"{type(e).__name__}: {e}"[:200]}
    with _lock:
        _state["steps"].append(result)
    print(f"[warmup] {result}", flush=True)


def _run() -> None:
    t = time.time()
    # 1. 檢索索引：載入嵌入模型並把所有段落做成向量（版本 B 另外建 BM25）
    _step(f"檢索索引（{EMBED_MODEL}，版本 {RAG_VERSION}）",
          lambda: get_bm25() if RAG_VERSION == "B" else get_index())
    # 2. 生成模型：送一句很短的話，讓 Ollama 把模型載進記憶體
    _step(f"生成模型（{LOCAL_MODEL}）",
          lambda: generate_local([{"role": "user", "content": "你好，請回覆「好」。"}]))
    # 3. 護欄 LLM 層：模型和生成模型不同時才需要另外載入，但走一次也確認 prompt 與格式正常
    def _guardrail():
        v = classify("請問期中考範圍是什麼？")
        if not v.ok:
            raise RuntimeError(v.reason)
    _step(f"護欄 LLM 層（{GUARDRAIL_MODEL}）", _guardrail)
    with _lock:
        _state["seconds"] = round(time.time() - t, 1)
        _state["done"] = True
    print(f"[warmup] 完成，共 {_state['seconds']} 秒", flush=True)


def start() -> None:
    with _lock:
        if _state["started"] is not None:
            return
        _state["started"] = time.strftime("%Y-%m-%d %H:%M:%S")
    threading.Thread(target=_run, name="warmup", daemon=True).start()


def status() -> dict:
    with _lock:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in _state.items()}
