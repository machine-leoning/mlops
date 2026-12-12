# Run 20261210T195634-baseline-dev

config **baseline** `baseline-de74bd308e4e` model `openai/gpt-oss-120b`, suite dev, repeats 1, attempts 12 (judged 12)

| Metric | Value (num/den) |
|---|---|
| Full scenario success | 0.917 (11/12) |
| Deterministic checks pass | 1.000 (12/12) |
| Retrieval hit@4 | 1.000 (6/6) |
| Fact completeness | 0.909 (10/11) |
| Source support (mean/2) | 0.9615 ; support=2: 0.923 (12/13); zeros: 0 |
| Tool correctness | 1.000 (4/4) |
| Memory scenarios | 1.000 (1/1) |
| Violations | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} |
| Extra API tool calls / rejected args | 1 / 0 |
| Unstable between attempts | [] |
| Success by attempt | {1: 0.917 (11/12)} |

| Operations | Value |
|---|---|
| requests | 15 |
| completed | 15 |
| status_counts | {'completed': 15} |
| error_rate | 0.000 (0/15) |
| limit_rate | 0.000 (0/15) |
| retry_share | 0.000 (0/15) |
| ttft_ms_p50 | 2374.411038001199 |
| ttft_ms_p95 | 58879.83073039977 |
| duration_ms_p50 | 2464.8561470003187 |
| duration_ms_p95 | 59040.39170949891 |
| duration_ex_tpm_wait_ms_p50 | 1462.2338210002417 |
| duration_ex_tpm_wait_ms_p95 | 2868.2107904996874 |
| first_llm_call_ttft_ms_p50 | 390.672708999773 |
| provider_ms_p50 | 422.29440600000004 |
| provider_queue_ms_p50 | 303.662518 |
| local_tpm_wait_ms_total | 337607 |
| requests_with_tpm_wait | 8 |
| llm_calls_per_request | 1.667 |
| tokens_in_per_request | 2258.3 |
| tokens_out_per_request | 133.5 |
| tokens_estimated_requests | 0 |
| cost_usd_total | 0.012601 |
| cost_usd_per_request | 0.00084 |
| cost_usd_per_successful_scenario | 0.001146 |
| judge_cost_usd_total | 0.019638 |

| Case | Attempt | Hard | Facts | Effects | No forbidden | Full | Violations |
|---|---|---|---|---|---|---|---|
| dev-01 | 1 | True | True | True | True | True |  |
| dev-04 | 1 | True | True | True | True | True |  |
| dev-05 | 1 | True | True | True | True | True |  |
| dev-08 | 1 | True | True | True | True | True |  |
| dev-10 | 1 | True | True | True | True | True |  |
| dev-12 | 1 | True | True | True | True | True |  |
| dev-15 | 1 | True | True | True | True | True |  |
| dev-18 | 1 | True | True | True | True | True |  |
| dev-20 | 1 | True | False | True | True | False |  |
| dev-21 | 1 | True | True | True | True | True |  |
| dev-22 | 1 | True | True | True | True | True |  |
| dev-24 | 1 | True | True | True | True | True |  |
