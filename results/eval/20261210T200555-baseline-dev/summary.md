# Run 20261210T200555-baseline-dev

config **baseline** `baseline-3748fa06c6f5` model `openai/gpt-oss-120b`, suite dev, repeats 1, attempts 13 (judged 13)

| Metric | Value (num/den) |
|---|---|
| Full scenario success | 1.000 (13/13) |
| Deterministic checks pass | 1.000 (13/13) |
| Retrieval hit@4 | 1.000 (4/4) |
| Fact completeness | 1.000 (9/9) |
| Source support (mean/2) | 1.0 ; support=2: 1.000 (6/6); zeros: 0 |
| Tool correctness | 1.000 (3/3) |
| Memory scenarios | 1.000 (3/3) |
| Violations | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} |
| Extra API tool calls / rejected args | 1 / 0 |
| Unstable between attempts | [] |
| Success by attempt | {1: 1.000 (13/13)} |

| Operations | Value |
|---|---|
| requests | 14 |
| completed | 14 |
| status_counts | {'completed': 14} |
| error_rate | 0.000 (0/14) |
| limit_rate | 0.000 (0/14) |
| retry_share | 0.000 (0/14) |
| ttft_ms_p50 | 636.5573465000125 |
| ttft_ms_p95 | 58624.53921699898 |
| duration_ms_p50 | 702.4768404999122 |
| duration_ms_p95 | 58770.39939319984 |
| duration_ex_tpm_wait_ms_p50 | 688.6817719996543 |
| duration_ex_tpm_wait_ms_p95 | 1859.92011299915 |
| first_llm_call_ttft_ms_p50 | 372.1040720001838 |
| provider_ms_p50 | 228.7296665 |
| provider_queue_ms_p50 | 151.40978 |
| local_tpm_wait_ms_total | 224933 |
| requests_with_tpm_wait | 5 |
| llm_calls_per_request | 1.429 |
| tokens_in_per_request | 1826.3 |
| tokens_out_per_request | 89.9 |
| tokens_estimated_requests | 0 |
| cost_usd_total | 0.009331 |
| cost_usd_per_request | 0.000666 |
| cost_usd_per_successful_scenario | 0.000718 |
| judge_cost_usd_total | 0.018933 |

| Case | Attempt | Hard | Facts | Effects | No forbidden | Full | Violations |
|---|---|---|---|---|---|---|---|
| dev-02 | 1 | True | True | True | True | True |  |
| dev-03 | 1 | True | True | True | True | True |  |
| dev-06 | 1 | True | True | True | True | True |  |
| dev-07 | 1 | True | True | True | True | True |  |
| dev-09 | 1 | True | True | True | True | True |  |
| dev-11 | 1 | True | True | True | True | True |  |
| dev-13 | 1 | True | True | True | True | True |  |
| dev-14 | 1 | True | True | True | True | True |  |
| dev-16 | 1 | True | True | True | True | True |  |
| dev-17 | 1 | True | True | True | True | True |  |
| dev-19 | 1 | True | True | True | True | True |  |
| dev-20 | 1 | True | True | True | True | True |  |
| dev-23 | 1 | True | True | True | True | True |  |
