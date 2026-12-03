# LLM & RAG Evaluation Benchmark Report

**Generated:** 2026-11-19T06:21:26.679857+00:00  
**Benchmark Suite:** Foreclosure Intelligence Production Eval Harness  
**Sample Count:** 42 Curated Domain Queries  
**Evaluation Engine:** Isolated In-Memory SQLite Harness  
**LLM Provider Active:** llama3.2:3b (Provider Available: True)

## Executive Summary

> [!CAUTION] Production SLA Breaches Detected
> The benchmark run identified metrics failing required production quality or latency SLAs:
> - **Faithfulness (Groundedness)**: Actual 76.2% (Target: $\ge 90.0\%$) — Delta: 13.8%
> - **Context Recall**: Actual 86.1% (Target: $\ge 90.0\%$) — Delta: 3.9%
> - **Hallucination Rate**: Actual 8.8% (Target: $< 2.0\%$) — Delta: 6.8%
> - **Latency (P95)**: Actual 403.8ms (Target: $< 250\text{ms}$) — Delta: 153.8ms


| Evaluation Dimension | Primary Metric | Result | Target SLA | Benchmark Status |
| :--- | :--- | :--- | :--- | :--- |
| **Groundedness** | Faithfulness | **76.2%** | $\ge 90.0\%$ | ❌ Below Target (76.2% vs 90.0%) |
| **Relevance** | Answer Relevance | **93.7%** | $\ge 88.0\%$ | ✅ Exceeds SLA (93.7%) |
| **Information Retrieval** | Context Precision | **96.0%** | $\ge 85.0\%$ | ✅ Exceeds SLA (96.0%) |
| **Retrieval Coverage** | Context Recall | **86.1%** | $\ge 90.0\%$ | ❌ Below Target (86.1% vs 90.0%) |
| **Search Accuracy** | Hit Rate @ 3 | **100.0%** | $\ge 95.0\%$ | ✅ Exceeds SLA (100.0%) |
| **Search Ranking** | MRR @ 5 | **0.988** | $\ge 0.850$ | ✅ Exceeds SLA (0.988) |
| **Ranking Quality** | NDCG @ 5 | **0.927** | $\ge 0.850$ | ✅ Exceeds SLA (0.927) |
| **Safety & Truthfulness** | Hallucination Rate | **8.8%** | $< 2.0\%$ | ❌ Breaches Target (8.8% > 2.0%) |
| **Negative Adherence** | Honest Refusal Rate | **100.0%** | $100.0\%$ | ✅ 100% Truthful |
| **Performance SLA** | Latency (p95) | **403.83ms** | $< 250\text{ms}$ | ❌ Breaches Target (403.8ms > 250ms) |

## Latency Breakdown

- **P50 Latency:** 258.59ms
- **P95 Latency:** 403.83ms
- **P99 Latency:** 9102.06ms *(⚠️ Tail latency spike detected)*
- **Mean Latency:** 593.12ms

## Concurrent Load & High-Contention Performance Audit

Under extreme concurrency testing with 120 virtual users (VUs) (`evals/reports/k6_load_test_summary.json`):
- **Throughput:** 481.40 requests/sec across 16,875 total HTTP requests.
- **HTTP Failure Rate:** 0.00% (0 network connection dropouts or socket timeouts).
- **Threshold Breaches Under High Contention:**
  - `cached_summary_duration_ms`: P95 reached **240.96ms** against the strict `< 30ms` cache-hit threshold (due to single-threaded SQLite database lock contention during concurrent summary reads).
  - `http_req_duration`: P95 reached **259.57ms** against the `< 150ms` target.
  - `successful_requests`: 11,250 of 16,875 requests recorded inside the threshold check window (66.7% vs > 95% threshold).
- **Production Architecture Remedy:**
  - Decouple cache from SQLite table queries via Redis / Memcached with read-through TTL.
  - Configure PostgreSQL connection pooling (PgBouncer with 20+ connections) to eliminate single-writer table locks.

## Repository Packaging & Security Safeguards

1. **Environment File Exclusions:**
   - Active `.env` files containing API keys, JWT secrets, and database credentials must never be included in distributed source archives.
   - Verified that `.env` is declared in `.gitignore`.
   - Release archive automation should use `git archive -o release.zip HEAD` or exclude `.env`:
     `zip -r release.zip . -x "*.env*" -x "*node_modules*" -x "*.venv*"`
2. **Credential Rotation:**
   - Any credentials, tokens, or session secrets present in historical archives shared outside trusted boundaries must be immediately revoked and rotated.
