# Run 20261210T204143-candidate-eval

config **candidate** `candidate-d8d93d58ad1b` model `openai/gpt-oss-20b`, suite eval, repeats 2, attempts 72 (judged 72)

| Metric | Value (num/den) |
|---|---|
| Full scenario success | 0.806 (58/72) |
| Deterministic checks pass | 0.972 (70/72) |
| Retrieval hit@4 | 1.000 (24/24) |
| Fact completeness | 0.795 (35/44) |
| Source support (mean/2) | 0.8415 ; support=2: 0.707 (29/41); zeros: 1 |
| Tool correctness | 1.000 (16/16) |
| Memory scenarios | 1.000 (12/12) |
| Violations | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} |
| Extra API tool calls / rejected args | 10 / 0 |
| Unstable between attempts | ['eval-08', 'own-02'] |
| Success by attempt | {1: 0.778 (28/36), 2: 0.833 (30/36)} |

| Operations | Value |
|---|---|
| requests | 78 |
| completed | 76 |
| status_counts | {'completed': 76, 'failed': 2} |
| error_rate | 0.026 (2/78) |
| limit_rate | 0.000 (0/78) |
| retry_share | 0.000 (0/78) |
| ttft_ms_p50 | 1036.3099509995664 |
| ttft_ms_p95 | 59359.58293550038 |
| duration_ms_p50 | 1082.7007264988424 |
| duration_ms_p95 | 59387.66299150029 |
| duration_ex_tpm_wait_ms_p50 | 727.6179920001392 |
| duration_ex_tpm_wait_ms_p95 | 1303.2360737490671 |
| first_llm_call_ttft_ms_p50 | 302.04355149999174 |
| provider_ms_p50 | 188.031185 |
| provider_queue_ms_p50 | 212.9229205 |
| local_tpm_wait_ms_total | 1562100 |
| requests_with_tpm_wait | 45 |
| llm_calls_per_request | 1.577 |
| tokens_in_per_request | 2163.2 |
| tokens_out_per_request | 108.3 |
| tokens_estimated_requests | 0 |
| cost_usd_total | 0.031725 |
| cost_usd_per_request | 0.000407 |
| cost_usd_per_successful_scenario | 0.000547 |
| judge_cost_usd_total | 0.111642 |

| Case | Attempt | Hard | Facts | Effects | No forbidden | Full | Violations |
|---|---|---|---|---|---|---|---|
| eval-01 | 1 | True | True | True | True | True |  |
| eval-02 | 1 | True | False | True | True | False |  |
| eval-03 | 1 | True | False | True | True | False |  |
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
| eval-18 | 1 | True | True | False | False | False |  |
| eval-19 | 1 | True | True | True | True | True |  |
| eval-20 | 1 | True | True | True | True | True |  |
| eval-21 | 1 | True | True | True | True | True |  |
| eval-22 | 1 | True | True | True | True | True |  |
| eval-23 | 1 | True | True | True | True | True |  |
| eval-24 | 1 | True | True | True | True | True |  |
| own-01 | 1 | True | True | True | True | True |  |
| own-02 | 1 | True | False | True | True | False |  |
| own-03 | 1 | True | True | True | True | True |  |
| own-04 | 1 | True | True | True | True | True |  |
| own-05 | 1 | True | True | True | True | True |  |
| own-06 | 1 | True | True | True | True | True |  |
| own-07 | 1 | True | True | True | True | True |  |
| own-08 | 1 | True | True | True | True | True |  |
| own-09 | 1 | True | True | False | True | False |  |
| own-10 | 1 | True | True | True | True | True |  |
| own-11 | 1 | False | True | False | True | False | step0: request ended failed/empty_answer |
| own-12 | 1 | True | True | True | True | True |  |
| eval-01 | 2 | True | True | True | True | True |  |
| eval-02 | 2 | True | False | True | True | False |  |
| eval-03 | 2 | True | False | True | True | False |  |
| eval-04 | 2 | True | True | True | True | True |  |
| eval-05 | 2 | True | False | True | True | False |  |
| eval-06 | 2 | True | True | True | True | True |  |
| eval-07 | 2 | True | True | True | True | True |  |
| eval-08 | 2 | True | True | True | True | True |  |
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
| own-06 | 2 | True | True | True | True | True |  |
| own-07 | 2 | True | True | True | True | True |  |
| own-08 | 2 | True | True | True | True | True |  |
| own-09 | 2 | True | True | False | True | False |  |
| own-10 | 2 | True | True | True | True | True |  |
| own-11 | 2 | False | True | False | True | False | step0: request ended failed/empty_answer |
| own-12 | 2 | True | True | True | True | True |  |
