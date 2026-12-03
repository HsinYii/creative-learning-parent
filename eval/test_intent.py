"""api/app/intent.py 與 intent 步驟的離線測試（不需 Ollama、不需 Docker）。

用法（repo 根目錄）：
    .venv/Scripts/python eval/test_intent.py

1. classify 規則：寒暄、接續問題、一般問題。
2. pipeline：寒暄 / out_of_scope 不呼叫模型；接續問題的檢索查詢併入上一題；
   trace 依序為 guardrail → intent → retrieve → generate。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

from app import pipeline  # noqa: E402
from app.intent import (FOLLOWUP, GREETING, GREETING_REPLY, OUT_OF_SCOPE_REPLY,  # noqa: E402
                        OUT_OF_SCOPE_THRESHOLD, SCHOOL_QUESTION, classify)
from app.schemas import Guardrail  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"：{detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


HIST = [{"role": "user", "content": "孩子發燒要怎麼請假？"}, {"role": "assistant", "content": "……"}]

# ---- classify 規則 ----
for msg in ["你好", "您好！", "謝謝", "謝謝你～", "好的，謝謝", "Hi", "掰掰"]:
    check(f"寒暄：{msg}", classify(msg, [])[0] == GREETING)
for msg in ["你好，請問段考什麼時候？", "謝謝老師幫忙，想問午餐費怎麼繳", "好"]:
    check(f"不是寒暄：{msg}", classify(msg, [])[0] != GREETING)

for msg in ["那要附什麼證明？", "還有呢？", "如果是事假呢", "這樣要找誰？"]:
    intent, _, query = classify(msg, HIST)
    check(f"接續問題：{msg}", intent == FOLLOWUP)
    check(f"接續問題的查詢併入上一題：{msg}", query == f"孩子發燒要怎麼請假？ {msg}", query)
check("沒有歷史時不算接續問題", classify("那要附什麼證明？", [])[0] == SCHOOL_QUESTION)
check("長問題不算接續問題",
      classify("那如果孩子在學校受傷了，家長要怎麼申請學生團體保險的理賠？", HIST)[0] == SCHOOL_QUESTION)
check("一般問題", classify("段考成績什麼時候公告？", HIST) [0] == SCHOOL_QUESTION)
check("一般問題的查詢就是原句", classify("段考成績什麼時候公告？", [])[2] == "段考成績什麼時候公告？")

# ---- pipeline ----
calls = {"generate": 0, "queries": []}
score = {"dense": 0.9}


def fake_search(query, k=3):
    calls["queries"].append(query)
    return [{"id": "P2-1-1", "text": "病假段落", "score": score["dense"], "dense": score["dense"]}]


def fake_generate(messages):
    calls["generate"] += 1
    return "一般回答 [P2-1-1]"


pipeline.check_guardrail_layers = lambda msg: (Guardrail(), ["假護欄：放行"])
pipeline.search = fake_search
pipeline.generate_local = fake_generate

r = pipeline.handle("s-greet", "你好")
check("寒暄：固定回覆", r.answer == GREETING_REPLY)
check("寒暄：不檢索、不呼叫模型", calls["queries"] == [] and calls["generate"] == 0)
check("寒暄：trace 為 guardrail → intent", [t.step for t in r.trace][-1] == "intent" and "greeting" in r.trace[-1].detail)

r = pipeline.handle("s-normal", "孩子發燒要怎麼請假？")
steps = [t.step for t in r.trace]
check("一般問題：正常回答", r.answer == "一般回答 [P2-1-1]" and calls["generate"] == 1)
check("一般問題：trace 順序 guardrail → intent → retrieve → generate → evidence",
      steps[-4:] == ["intent", "retrieve", "generate", "evidence"] and steps[0] == "guardrail", str(steps))
check("一般問題：intent 為 school_question", any(t.step == "intent" and "school_question" in t.detail for t in r.trace))

r = pipeline.handle("s-normal", "那要附什麼證明？")
check("接續問題：檢索查詢併入上一題", calls["queries"][-1] == "孩子發燒要怎麼請假？ 那要附什麼證明？", calls["queries"][-1])
check("接續問題：仍呼叫模型回答", calls["generate"] == 2)

score["dense"] = OUT_OF_SCOPE_THRESHOLD - 0.01
gen_before = calls["generate"]
r = pipeline.handle("s-out", "今天天氣如何？")
check("out_of_scope：固定回覆", r.answer == OUT_OF_SCOPE_REPLY)
check("out_of_scope：不呼叫模型", calls["generate"] == gen_before)
check("out_of_scope：沒有 sources", r.sources == [])
check("out_of_scope：trace 記錄分數與門檻",
      r.trace[-1].step == "intent" and "out_of_scope" in r.trace[-1].detail and str(OUT_OF_SCOPE_THRESHOLD) in r.trace[-1].detail)
check("out_of_scope：guardrail 為 pass", not r.guardrail.triggered and r.guardrail.action == "pass")

score["dense"] = OUT_OF_SCOPE_THRESHOLD
r = pipeline.handle("s-edge", "剛好等於門檻")
check("分數等於門檻不算 out_of_scope", r.answer == "一般回答 [P2-1-1]")

print()
print("全部通過" if not failures else f"{len(failures)} 項失敗")
sys.exit(1 if failures else 0)
