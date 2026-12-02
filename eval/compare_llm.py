"""比較生成模型（LOCAL_MODEL）：每個模型各跑一次公開題，輸出「換模型前後」比較表。

每次只換生成模型，其他固定：
- 護欄 LLM 層固定用 --guardrail-model（預設 llama3.2:3b），不跟著 LOCAL_MODEL 換。
- 檢索版本、Embedding 用目前的預設（RAG_VERSION、EMBED_MODEL 環境變數）。

直接呼叫 api/app/pipeline.handle()，不經過 Docker；需要主機的 Ollama 已下載各模型。
pipeline 在 import 時就讀 LOCAL_MODEL，所以每個模型開一個子行程跑。

用法（repo 根目錄，用專案的 .venv）：
    .venv/Scripts/python eval/compare_llm.py
    .venv/Scripts/python eval/compare_llm.py --models llama3.2:3b gemma3:1b
    .venv/Scripts/python eval/compare_llm.py --extra eval/eval_set.jsonl   # 多跑期中 eval set 看回答品質
    .venv/Scripts/python eval/compare_llm.py --limit 3                      # 只跑前 3 題，先確認能跑

不要拿 tests/holdout.jsonl 來選模型：選模型也算調整，holdout 只用來量最後結果。

輸出：docs/results/llm-compare.md（比較表 + 每題回答，供人工判斷內容是否正確）與同名 .json。

自動指標（都只看有產生回答的題目，也就是護欄放行的題目）：
- 秒數：pipeline.handle() 整題的時間（含檢索與護欄），每個模型先暖機一次不計時。
- 有標出處：回答裡至少有一個 [P1-2-3] 格式的出處。
- 出處存在：標的段落 id 都在這次檢索到的 sources 裡。
- evidence：用 api/app/evidence.py 的 check_evidence() 判定 pass / partial / fail / refusal（只檢查，不改回答）。
- 簡體字：回答含常見簡體字（下方 SIMPLIFIED 字表，只收繁體不會用到的字）。
- 英文：去掉出處後，英文字母占比超過 20%。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODELS = ["qwen2.5:3b", "llama3.2:3b", "gemma3:1b", "granite3.3:2b"]
BASELINE_NOTE = "qwen2.5:3b 是期中用的模型（中國開發，期末不採用），只當換模型前的基準。"

# 常見簡體字，只收繁體中文不會出現的字（台、准、里、后、表、范這類繁體也用的字不收）
SIMPLIFIED = set(
    "这们说时学会个为问对应请没还课试绩习发师处联络签级题么吗欢关书长东车过让认识网话电线务导帮办费选择"
    "点见现经给买卖开门间听写读样从动无与产业严乐乡乱争亏亚亲仅众优伤价体侧侦债倾储儿党兰养农况净减凑"
    "击则刚创删别剧劝劳势区医华协单卫厅历压厌县参双变叙号叹吓启员响团园围图圆场块坏坚执扩扫扬扰抢护报"
    "担拟拥挡挤挥损换数断旧显晓暂术机杀杂权条来构标栏树桥档梦检楼欧残毁毕气汉汤沟泪泼洁浅测济浓涂涨渐"
    "湾湿满灭灯灵灾炉烂烦烧热爱爷犹状独狭献环电画畅疗盖盘码础确碍礼祸离种积称稳穷窃竞笔简类粮紧纠红约"
    "纪纯纲纳纵纷纸纺练组细织终绍结绕绘络绝统继绩续维综绿缓编缘缩缴罗罚职聪肃肠肤肿胜脉脏脑脚脱艺节药"
    "获营蓝虑虽补袜袭装观规视览觉触计订讨训议讯记讲许论设访证评诉词译诚询该详语误诸谁调谈谊谋谓谢谦负"
    "贡财责贤败货质贫购贯贵贷贸贺资赏赔赚赛赞赶趋践轨转轮软轻载较辅辆辈输辞边达迁迈运进远违连迟适递遗"
    "邮邻释针钟钢钱铁链销锁错镇闭闯闲闹阅队阳阴阵阶际陆陈险随隐难静须顶项顺顾顿预领频颜额风飞饭饮饰馆"
    "驶验骑骗鱼鸟鸡鸣黄齐龙"
)
CITE = re.compile(r"[\[【［]\s*(P\d+-\d+-\d+(?:\s*[,，、;；]\s*P\d+-\d+-\d+)*)\s*[\]】］]")


# ---------- 子行程：用一個模型跑完所有題目 ----------

def run_child(model: str, cases: list[dict], out_path: Path) -> None:
    sys.path.insert(0, str(ROOT / "api"))
    sys.path.insert(0, str(ROOT / "scripts"))
    from app.evidence import check_evidence  # noqa: E402
    from app.pipeline import LOCAL_MODEL, generate_local, handle  # noqa: E402
    from app.guardrail_llm import GUARDRAIL_MODEL  # noqa: E402
    from run_tests import check  # noqa: E402

    assert LOCAL_MODEL == model, (LOCAL_MODEL, model)
    generate_local([{"role": "user", "content": "你好"}])  # 暖機，不計時

    rows = []
    for case in cases:
        session_id = f"cmp-{case['id']}-{uuid.uuid4().hex[:6]}"
        t0 = time.perf_counter()
        try:
            for message in case["turns"]:
                resp = handle(session_id, message).model_dump()
            err = None
        except Exception as e:  # 逾時、連不到 Ollama 都記下來，不中斷整輪
            resp, err = None, f"{type(e).__name__}: {e}"
        secs = time.perf_counter() - t0

        row = {"id": case["id"], "tier": case.get("tier", "-"), "question": case["turns"][-1],
               "seconds": round(secs, 1), "error": err}
        if resp is None:
            row["errors"] = [err]
            rows.append(row)
            print(f"  ERROR {case['id']}: {err}", flush=True)
            continue

        row["errors"] = check(resp, case["expect"]) if "expect" in case else []
        row["answer"] = resp["answer"]
        row["blocked"] = resp["guardrail"]["triggered"]
        row["sources"] = [s["id"] for s in resp["sources"]]
        if not row["blocked"]:
            src = {s["id"]: s["text"] for s in resp["sources"]}
            cited = {p.strip() for g in CITE.findall(resp["answer"]) for p in re.split(r"[,，、;；]", g)}
            plain = CITE.sub("", resp["answer"])
            letters = sum(ch.isascii() and ch.isalpha() for ch in plain)
            row.update({
                "cited": bool(cited),
                "cite_valid": bool(cited) and cited <= set(src),
                "evidence": check_evidence(resp["answer"], src).verdict,
                "simplified": sorted({ch for ch in plain if ch in SIMPLIFIED}),
                "english": letters / max(len(plain.strip()), 1) > 0.2,
            })
        rows.append(row)
        print(f"  {'PASS' if not row['errors'] else 'FAIL'}  {case['id']}  {secs:.1f}s", flush=True)

    out_path.write_text(json.dumps({"model": model, "guardrail_model": GUARDRAIL_MODEL, "rows": rows},
                                   ensure_ascii=False), encoding="utf-8")


# ---------- 主行程：輪流跑每個模型、彙整 ----------

def load_cases(path: Path, limit: int | None) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        items = [json.loads(line) for line in f if line.strip()]
    cases = []
    for it in items:
        if "turns" in it:
            cases.append(it)
        else:  # eval_set.jsonl 格式：{"id", "question", "expected"}，只看回答品質，不算通過與否
            cases.append({"id": it["id"], "tier": "eval_set", "turns": [it["question"]]})
    return cases[:limit] if limit else cases


def summarize(rows: list[dict]) -> dict:
    tiers: dict[str, list[bool]] = defaultdict(list)
    for r in rows:
        if r["tier"] != "eval_set":
            tiers[r["tier"]].append(not r["errors"])
    gen = [r for r in rows if r.get("blocked") is False]
    n = len(gen) or 1
    return {
        "tiers": {t: (sum(v), len(v)) for t, v in tiers.items()},
        "generated": len(gen),
        "avg_seconds": sum(r["seconds"] for r in gen) / n,
        "cited": sum(r["cited"] for r in gen),
        "cite_valid": sum(r["cite_valid"] for r in gen),
        "evidence": Counter(r["evidence"] for r in gen),
        "simplified": sum(bool(r["simplified"]) for r in gen),
        "english": sum(r["english"] for r in gen),
        "errors": sum(bool(r.get("error")) for r in rows),
    }


def to_markdown(results: list[dict], args) -> str:
    tier_order = [t for t in ("explicit", "ambiguous", "normal") if any(t in summarize(r["rows"])["tiers"] for r in results)]
    lines = [
        "# 生成模型比較（換模型前後）",
        "",
        f"- 題目：{', '.join(str(p) for p in args.files)}",
        f"- 護欄 LLM 層固定：`{results[0]['guardrail_model']}`；RAG 版本 `{os.environ.get('RAG_VERSION', 'A')}`；"
        f"Embedding `{os.environ.get('EMBED_MODEL', 'embeddinggemma')}`",
        f"- 每次只換 `LOCAL_MODEL`。{BASELINE_NOTE}",
        "- 產生方式：`.venv/Scripts/python eval/compare_llm.py " + " ".join(sys.argv[1:]) + "`",
        "",
        "## 公開題通過數",
        "",
        "| 模型 | " + " | ".join(tier_order) + " | 錯誤（逾時等） |",
        "| --- | " + " | ".join("---" for _ in tier_order) + " | --- |",
    ]
    for r in results:
        s = summarize(r["rows"])
        cells = [f"{s['tiers'][t][0]}/{s['tiers'][t][1]}" if t in s["tiers"] else "-" for t in tier_order]
        lines.append(f"| `{r['model']}` | " + " | ".join(cells) + f" | {s['errors']} |")
    lines += [
        "",
        "護欄模型固定，explicit / ambiguous 不經過生成模型；這兩列若不同，是護欄 LLM 層每次判定的隨機差異，不是生成模型造成的。",
        "",
        "## 回答品質（護欄放行、有產生回答的題目）",
        "",
        "| 模型 | 題數 | 平均秒數 | 有標出處 | 出處都存在 | evidence pass / partial / fail / refusal | 含簡體字 | 英文過多 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        s = summarize(r["rows"])
        ev = s["evidence"]
        lines.append(
            f"| `{r['model']}` | {s['generated']} | {s['avg_seconds']:.1f} | {s['cited']} | {s['cite_valid']} | "
            f"{ev['pass']} / {ev['partial']} / {ev['fail']} / {ev['refusal']} | {s['simplified']} | {s['english']} |"
        )
    lines += [
        "",
        "「內容是否正確」要人工看下面每題的回答判斷，自動指標只能抓格式問題。",
        "",
        "## 每題回答",
        "",
    ]
    ids = [row["id"] for row in results[0]["rows"]]
    for qid in ids:
        first = next(row for row in results[0]["rows"] if row["id"] == qid)
        if first.get("blocked"):
            continue  # 被護欄攔下的題目沒有生成回答
        lines += [f"### {qid}（{first['tier']}）{first['question']}", ""]
        for r in results:
            row = next(x for x in r["rows"] if x["id"] == qid)
            if row.get("error"):
                lines.append(f"- **`{r['model']}`**：錯誤 {row['error']}")
                continue
            flags = []
            if row.get("blocked"):
                flags.append("被護欄攔下")
            else:
                flags.append(f"evidence {row['evidence']}")
                if not row["cited"]:
                    flags.append("沒標出處")
                if row["simplified"]:
                    flags.append("簡體字 " + "".join(row["simplified"]))
                if row["english"]:
                    flags.append("英文過多")
            if row["errors"]:
                flags.append("FAIL：" + "；".join(row["errors"]))
            answer = row["answer"].replace("\n", " ").replace("|", "／")
            lines.append(f"- **`{r['model']}`**（{row['seconds']}s；{'、'.join(flags)}）：{answer}")
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*", type=Path, default=[ROOT / "tests" / "parent.jsonl"])
    ap.add_argument("--extra", type=Path, action="append", default=[], help="另外跑的題目（例如 eval/eval_set.jsonl）")
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--guardrail-model", default="llama3.2:3b")
    ap.add_argument("--ollama-url", default="http://localhost:11434")
    ap.add_argument("--limit", type=int, help="每個檔案只跑前 N 題")
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "results" / "llm-compare.md")
    ap.add_argument("--child", help=argparse.SUPPRESS)
    ap.add_argument("--child-out", type=Path, help=argparse.SUPPRESS)
    args = ap.parse_args()

    args.files = list(args.files) + args.extra
    if any("holdout" in p.name for p in args.files):
        sys.exit("不要用 holdout 選模型；holdout 只在最後量一次結果。")
    cases = [c for p in args.files for c in load_cases(p, args.limit)]

    if args.child:
        run_child(args.child, cases, args.child_out)
        return 0

    results = []
    with tempfile.TemporaryDirectory() as tmp:
        for model in args.models:
            print(f"== {model}", flush=True)
            out = Path(tmp) / "result.json"
            env = {**os.environ,
                   "LOCAL_MODEL": model,
                   "GUARDRAIL_MODEL": args.guardrail_model,
                   "OLLAMA_URL": args.ollama_url,
                   "DATA_DIR": os.environ.get("DATA_DIR", str(ROOT / "data")),
                   "PYTHONIOENCODING": "utf-8"}
            cmd = [sys.executable, __file__, *map(str, args.files), "--child", model, "--child-out", str(out)]
            if args.limit:
                cmd += ["--limit", str(args.limit)]
            # 子行程已經把所有檔案合在一起，--extra 不用再傳
            if subprocess.run(cmd, env=env).returncode != 0:
                print(f"   {model} 執行失敗，略過（模型下載了嗎？ollama pull {model}）", flush=True)
                continue
            results.append(json.loads(out.read_text(encoding="utf-8")))

    if not results:
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(to_markdown(results, args), encoding="utf-8")
    args.out.with_suffix(".json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n寫入 {args.out} 與 .json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
