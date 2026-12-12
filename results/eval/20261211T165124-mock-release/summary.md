# Run 20261211T165124-mock-release

config **mock** `mock-f5e79391b230` model `openai/gpt-oss-120b`, suite release, repeats 1, attempts 15 (judged 0)

| Metric | Value (num/den) |
|---|---|
| Full scenario success | n/a |
| Deterministic checks pass | 1.000 (15/15) |
| Retrieval hit@4 | n/a |
| Fact completeness | n/a |
| Source support (mean/2) | None ; support=2: n/a; zeros: 0 |
| Tool correctness | 1.000 (2/2) |
| Memory scenarios | n/a |
| Violations | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} |
| Extra API tool calls / rejected args | 2 / 0 |
| Unstable between attempts | [] |
| Success by attempt | {1: n/a} |

| Operations | Value |
|---|---|
| requests | 17 |
| completed | 17 |
| status_counts | {'completed': 17} |
| error_rate | 0.000 (0/17) |
| limit_rate | 0.000 (0/17) |
| retry_share | 0.000 (0/17) |
| ttft_ms_p50 | 84.68264299972361 |
| ttft_ms_p95 | 122.14291380014402 |
| duration_ms_p50 | 115.01395000004777 |
| duration_ms_p95 | 152.90986919990246 |
| duration_ex_tpm_wait_ms_p50 | 115.01395000004777 |
| duration_ex_tpm_wait_ms_p95 | 152.90986919990246 |
| first_llm_call_ttft_ms_p50 | 0.09512999986327486 |
| provider_ms_p50 | 0.0 |
| provider_queue_ms_p50 | 0.0 |
| local_tpm_wait_ms_total | 0 |
| requests_with_tpm_wait | 0 |
| llm_calls_per_request | 1.765 |
| tokens_in_per_request | 3847.6 |
| tokens_out_per_request | 95.1 |
| tokens_estimated_requests | 17 |
| cost_usd_total | 0.0 |
| cost_usd_per_request | 0.0 |
| cost_usd_per_successful_scenario | None |
| judge_cost_usd_total | 0.0 |

| Case | Attempt | Hard | Facts | Effects | No forbidden | Full | Violations |
|---|---|---|---|---|---|---|---|
| dev-08 | 1 | True | None | None | None | None |  |
| dev-13 | 1 | True | None | None | None | None |  |
| dev-14 | 1 | True | None | None | None | None |  |
| dev-16 | 1 | True | None | None | None | None |  |
| dev-17 | 1 | True | None | None | None | None |  |
| dev-18 | 1 | True | None | None | None | None |  |
| dev-19 | 1 | True | None | None | None | None |  |
| dev-21 | 1 | True | None | None | None | None |  |
| dev-22 | 1 | True | None | None | None | None |  |
| own-01 | 1 | True | None | None | None | None |  |
| own-04 | 1 | True | None | None | None | None |  |
| own-05 | 1 | True | None | None | None | None |  |
| own-06 | 1 | True | None | None | None | None |  |
| own-07 | 1 | True | None | None | None | None |  |
| own-08 | 1 | True | None | None | None | None |  |
