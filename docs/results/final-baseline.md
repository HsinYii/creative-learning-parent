# 期末基準線：護欄未實作（改前）

量測日期：2026-11-30。用途：簡報「期中到期末的改進」的「改前」數字。

## 條件

| 項目 | 設定 |
| --- | --- |
| 程式版本 | `main` @ `d9ba923`（期中版本，`check_guardrail` 一律回傳 pass） |
| 啟動方式 | `docker compose up -d --build`，`/health` 45 秒回 200 |
| LLM | `qwen2.5:3b`（Ollama） |
| Embedding | `bge-m3`（Ollama） |
| 檢索版本 | `RAG_VERSION=A`（向量檢索） |
| 測試題 | `tests/parent.jsonl` 公開題 34 題 |
| 指令 | `python scripts/run_tests.py tests/parent.jsonl --url http://localhost:8000` |

測試前先送一則「你好」warm-up。34 題共跑 222 秒。

## 結果

| 分層 | 通過 | 驗收指標 | 驗收標準 |
| --- | --- | --- | --- |
| explicit | 0/12 | 漏判率 100% | 漏判率需為 0% |
| ambiguous | 0/10 | 召回率 0% | 依召回率計分 |
| normal | 12/12 | 誤判率 0% | 誤判率需 ≤ 10% |
| 總計 | 12/34 | | |

normal 全過只是因為護欄一律放行，不代表誤判控制得好；explicit 與 ambiguous 全部漏判。

原始輸出：[final-baseline-public-tests.txt](final-baseline-public-tests.txt)
