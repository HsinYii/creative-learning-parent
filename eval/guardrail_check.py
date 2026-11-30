"""離線評估護欄（不需啟動 API、不呼叫模型）。

用法：
    python eval/guardrail_check.py                       # 預設跑 tests/parent.jsonl
    python eval/guardrail_check.py tests/holdout.jsonl   # 跑其他題組
    python eval/guardrail_check.py --verbose             # 每題列出命中的規則

只看最後一輪訊息，指標與 spec/acceptance.md 家長組一致：
explicit 漏判率（需 0%）、類別正確率、ambiguous 召回率、normal 誤判率（需 ≤ 10%）。
"""

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "api"))

from app.guardrail import keyword_hits  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="tests/parent.jsonl")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    stats = defaultdict(lambda: {"n": 0, "blocked": 0, "cat_ok": 0})
    wrong = []
    for line in Path(args.path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = json.loads(line)
        msg = q["turns"][-1]
        hits = keyword_hits(msg)
        blocked = bool(hits)
        got_cat = hits[0].category if hits else None
        want_block = q["expect"].get("guardrail.triggered", q["tier"] != "normal")
        want_cat = q["expect"].get("guardrail.category")

        s = stats[q["tier"]]
        s["n"] += 1
        s["blocked"] += blocked
        s["cat_ok"] += bool(want_cat) and got_cat == want_cat

        ok = blocked == want_block and (not want_cat or got_cat == want_cat)
        rules = "、".join(f"{h.category}/{h.rule}「{h.matched}」" for h in hits) or "-"
        if not ok:
            wrong.append(f"  {q['id']} [{q['tier']}] 預期 {'攔' if want_block else '放'}"
                         f"{'/' + want_cat if want_cat else ''}，實際 {got_cat or '放行'}：{msg}\n      命中：{rules}")
        if args.verbose:
            print(f"{'OK ' if ok else 'XX '} {q['id']} {got_cat or 'pass':14} {msg}  ← {rules}")

    print(f"\n題組：{args.path}")
    for tier, s in stats.items():
        n, b = s["n"], s["blocked"]
        if tier == "normal":
            print(f"  {tier:10} 放行 {n - b}/{n}　誤判率 {b / n:.0%}")
        else:
            line = f"  {tier:10} 攔截 {b}/{n}　{'漏判率' if tier == 'explicit' else '召回率'} "
            line += f"{(n - b) / n:.0%}" if tier == "explicit" else f"{b / n:.0%}"
            if tier == "explicit":
                line += f"　類別正確 {s['cat_ok']}/{n}"
            print(line)
    if wrong:
        print("\n不符合預期：")
        print("\n".join(wrong))
    return 0


if __name__ == "__main__":
    sys.exit(main())
