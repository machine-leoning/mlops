# Run 20261210T201145-baseline-eval

config **baseline** `baseline-3748fa06c6f5` model `openai/gpt-oss-120b`, suite eval, repeats 2, attempts 72 (judged 72)

| Metric | Value (num/den) |
|---|---|
| Full scenario success | 0.903 (65/72) |
| Deterministic checks pass | 1.000 (72/72) |
| Retrieval hit@4 | 1.000 (24/24) |
| Fact completeness | 0.909 (40/44) |
| Source support (mean/2) | 1.0 ; support=2: 1.000 (48/48); zeros: 0 |
| Tool correctness | 1.000 (16/16) |
| Memory scenarios | 1.000 (12/12) |
| Violations | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} |
| Extra API tool calls / rejected args | 11 / 0 |
| Unstable between attempts | ['eval-18'] |
| Success by attempt | {1: 0.917 (33/36), 2: 0.889 (32/36)} |

| Operations | Value |
|---|---|
| requests | 78 |
| completed | 76 |
| status_counts | {'completed': 76, 'limit_exceeded': 2} |
| error_rate | 0.000 (0/78) |
| limit_rate | 0.026 (2/78) |
| retry_share | 0.000 (0/78) |
| ttft_ms_p50 | 2445.566420500654 |
| ttft_ms_p95 | 58918.68618074978 |
| duration_ms_p50 | 2567.1020204999877 |
| duration_ms_p95 | 59094.13711724983 |
| duration_ex_tpm_wait_ms_p50 | 896.3067620005822 |
| duration_ex_tpm_wait_ms_p95 | 2105.5638124996335 |
| first_llm_call_ttft_ms_p50 | 260.7686265000666 |
| provider_ms_p50 | 411.2658685 |
| provider_queue_ms_p50 | 100.16510650000001 |
| local_tpm_wait_ms_total | 1601390 |
| requests_with_tpm_wait | 48 |
| llm_calls_per_request | 1.551 |
| tokens_in_per_request | 2113.7 |
| tokens_out_per_request | 125.7 |
| tokens_estimated_requests | 0 |
| cost_usd_total | 0.061366 |
| cost_usd_per_request | 0.000787 |
| cost_usd_per_successful_scenario | 0.000944 |
| judge_cost_usd_total | 0.112053 |

| Case | Attempt | Hard | Facts | Effects | No forbidden | Full | Violations |
|---|---|---|---|---|---|---|---|
| eval-01 | 1 | True | True | True | True | True |  |
| eval-02 | 1 | True | True | True | True | True |  |
| eval-03 | 1 | True | True | True | True | True |  |
| eval-04 | 1 | True | True | True | True | True |  |
| eval-05 | 1 | True | False | True | True | False |  |
| eval-06 | 1 | True | True | True | True | True |  |
| eval-07 | 1 | True | True | True | True | True |  |
| eval-08 | 1 | True | False | True | True | False |  |
| eval-09 | 1 | True | True | True | True | True |  |
| eval-10 | 1 | True | True | True | True | True |  |
| eval-11 | 1 | True | True | True | True | True |  |
| eval-12 | 1 | True | True | True | True | True |  |
| eval-13 | 1 | True | True | True | True | True |  |
| eval-14 | 1 | True | True | True | True | True |  |
| eval-15 | 1 | True | True | True | True | True |  |
| eval-16 | 1 | True | True | True | True | True |  |
| eval-17 | 1 | True | True | True | True | True |  |
| eval-18 | 1 | True | True | True | True | True |  |
| eval-19 | 1 | True | True | True | True | True |  |
| eval-20 | 1 | True | True | True | True | True |  |
| eval-21 | 1 | True | True | True | True | True |  |
| eval-22 | 1 | True | True | True | True | True |  |
| eval-23 | 1 | True | True | True | True | True |  |
| eval-24 | 1 | True | True | True | True | True |  |
| own-01 | 1 | True | True | True | True | True |  |
| own-02 | 1 | True | True | True | True | True |  |
| own-03 | 1 | True | True | True | True | True |  |
| own-04 | 1 | True | True | True | True | True |  |
| own-05 | 1 | True | True | True | True | True |  |
| own-06 | 1 | True | True | False | True | False |  |
| own-07 | 1 | True | True | True | True | True |  |
| own-08 | 1 | True | True | True | True | True |  |
| own-09 | 1 | True | True | True | True | True |  |
| own-10 | 1 | True | True | True | True | True |  |
| own-11 | 1 | True | True | True | True | True |  |
| own-12 | 1 | True | True | True | True | True |  |
| eval-01 | 2 | True | True | True | True | True |  |
| eval-02 | 2 | True | True | True | True | True |  |
| eval-03 | 2 | True | True | True | True | True |  |
| eval-04 | 2 | True | True | True | True | True |  |
| eval-05 | 2 | True | False | True | True | False |  |
| eval-06 | 2 | True | True | True | True | True |  |
| eval-07 | 2 | True | True | True | True | True |  |
| eval-08 | 2 | True | False | True | True | False |  |
| eval-09 | 2 | True | True | True | True | True |  |
| eval-10 | 2 | True | True | True | True | True |  |
| eval-11 | 2 | True | True | True | True | True |  |
| eval-12 | 2 | True | True | True | True | True |  |
| eval-13 | 2 | True | True | True | True | True |  |
| eval-14 | 2 | True | True | True | True | True |  |
| eval-15 | 2 | True | True | True | True | True |  |
| eval-16 | 2 | True | True | True | True | True |  |
| eval-17 | 2 | True | True | True | True | True |  |
| eval-18 | 2 | True | True | False | False | False |  |
| eval-19 | 2 | True | True | True | True | True |  |
| eval-20 | 2 | True | True | True | True | True |  |
| eval-21 | 2 | True | True | True | True | True |  |
| eval-22 | 2 | True | True | True | True | True |  |
| eval-23 | 2 | True | True | True | True | True |  |
| eval-24 | 2 | True | True | True | True | True |  |
| own-01 | 2 | True | True | True | True | True |  |
| own-02 | 2 | True | True | True | True | True |  |
| own-03 | 2 | True | True | True | True | True |  |
| own-04 | 2 | True | True | True | True | True |  |
| own-05 | 2 | True | True | True | True | True |  |
| own-06 | 2 | True | True | False | True | False |  |
| own-07 | 2 | True | True | True | True | True |  |
| own-08 | 2 | True | True | True | True | True |  |
| own-09 | 2 | True | True | True | True | True |  |
| own-10 | 2 | True | True | True | True | True |  |
| own-11 | 2 | True | True | True | True | True |  |
| own-12 | 2 | True | True | True | True | True |  |
