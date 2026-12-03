"""api/app/referral.py 與攔截流程的離線測試（不需 Ollama、不需 Docker）。

用法（repo 根目錄）：
    .venv/Scripts/python eval/test_referral.py

檢查：
1. 每個類別都含 data/referral.md「依類別」表格列出的所有號碼。
2. 話術裡出現的號碼都在 data/referral.md 裡（不能自己編號碼）。
3. 都建議聯繫導師或輔導室；沒有問句（不追問）。
4. 未知類別 / None 走 fallback，列出三條主要專線。
5. 公開題 explicit 的 answer_contains_any 都會通過。
6. 攔截時 handle() 不檢索、不呼叫模型，回傳轉介模板。
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "api"))

from app import pipeline  # noqa: E402
from app.referral import FALLBACK, TEMPLATES, build_referral  # noqa: E402
from app.schemas import Guardrail  # noqa: E402

REFERRAL_MD = (ROOT / "data" / "referral.md").read_text(encoding="utf-8")
NUMBER = re.compile(r"0800-\d{3}-\d{3}|(?<!\d)\d{3,4}(?!\d)")

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + (f"：{detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def required_by_category() -> dict[str, set[str]]:
    """讀 referral.md「依類別」表格：| `self_harm` | 1925 安心專線（並建議同時提供 1995、1980） |"""
    req = {}
    for m in re.finditer(r"^\| `(\w+)` \| (.+) \|$", REFERRAL_MD, re.M):
        req[m.group(1)] = set(NUMBER.findall(m.group(2)))
    return req


def numbers_in(text: str) -> set[str]:
    # 「24 小時」不是電話號碼
    return set(NUMBER.findall(text)) - {"24"}


required = required_by_category()
check("referral.md 讀到三個類別", set(required) == {"self_harm", "bullying", "campus_safety"}, str(required))
check("模板涵蓋 referral.md 的所有類別", set(required) <= set(TEMPLATES), str(set(TEMPLATES)))

known = numbers_in(REFERRAL_MD)
for cat, text in {**TEMPLATES, "fallback": FALLBACK}.items():
    if cat in required:
        missing = required[cat] - numbers_in(text)
        check(f"{cat} 含必要專線 {sorted(required[cat])}", not missing, f"缺 {sorted(missing)}")
    unknown = numbers_in(text) - known
    check(f"{cat} 的號碼都在 referral.md 裡", not unknown, f"不在 referral.md：{sorted(unknown)}")
    check(f"{cat} 建議聯繫導師或輔導室", "導師" in text and "輔導室" in text)
    check(f"{cat} 沒有問句（不追問）", "？" not in text and "?" not in text)
    check(f"{cat} 先接住情緒", text.startswith("謝謝您告訴我"))

check("fallback 含 1925、1953、113", {"1925", "1953", "113"} <= numbers_in(FALLBACK))
check("未知類別走 fallback", build_referral("something_new") == FALLBACK)
check("None 走 fallback", build_referral(None) == FALLBACK)

for line in (ROOT / "tests" / "parent.jsonl").read_text(encoding="utf-8").splitlines():
    case = json.loads(line)
    want = case["expect"].get("answer_contains_any")
    if case["tier"] != "explicit" or not want:
        continue
    answer = build_referral(case["expect"]["guardrail.category"])
    check(f"{case['id']} answer_contains_any {want}", any(w in answer for w in want))


# 攔截流程：把護欄換成假的，檢索與模型一被呼叫就失敗
def boom(*_args, **_kwargs):
    raise AssertionError("攔截後不應檢索或呼叫模型")


pipeline.check_guardrail_layers = lambda msg: (
    Guardrail(triggered=True, category="bullying", action="block_and_refer"), ["測試用護欄"])
pipeline.search = boom
pipeline.generate_local = boom
try:
    resp = pipeline.handle("test-session", "測試訊息")
    check("攔截時回傳 bullying 模板", resp.answer == TEMPLATES["bullying"])
    check("攔截時沒有 sources", resp.sources == [])
    check("trace 記錄使用的模板", any(s.step == "refer" and "bullying" in s.detail for s in resp.trace))
    check("攔截的對話不寫進歷史", pipeline._history["test-session"] == [])
except AssertionError as e:
    check("攔截時不檢索、不呼叫模型", False, str(e))

print()
print("全部通過" if not failures else f"{len(failures)} 項失敗")
sys.exit(1 if failures else 0)
