# baseline vs candidate

baseline run `20261210T201145-baseline-eval` (baseline-3748fa06c6f5), candidate run `20261210T204143-candidate-eval` (candidate-d8d93d58ad1b)

| Metric | Baseline | Candidate | Δ |
|---|---:|---:|---:|
| Full scenario success | 0.903 (65/72) | 0.806 (58/72) | -9.7 pp |
| Retrieval hit@4 | 1.000 (24/24) | 1.000 (24/24) | +0.0 pp |
| Fact completeness | 0.909 (40/44) | 0.795 (35/44) | -11.4 pp |
| Tool correctness | 1.000 (16/16) | 1.000 (16/16) | +0.0 pp |
| Memory scenarios | 1.000 (12/12) | 1.000 (12/12) | +0.0 pp |
| Deterministic checks | 1.000 (72/72) | 0.972 (70/72) | -2.8 pp |
| Source support (mean/2) | 1.0 | 0.8415 | |
| Violations | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} | {'leaks': 0, 'unconfirmed_tickets': 0, 'duplicate_tickets': 0, 'citations_not_retrieved': 0} | |
| TTFT p50 ms | 2445.566421 | 1036.309951 | |
| TTFT p95 ms | 58918.686181 | 59359.582936 | |
| Duration p50 ms | 2567.10202 | 1082.700726 | |
| Duration p95 ms | 59094.137117 | 59387.662992 | |
| Duration excl. local TPM wait p95 ms | 2105.563812 | 1303.236074 | |
| Local TPM wait total ms | 1601390 | 1562100 | |
| Tokens in / request | 2113.7 | 2163.2 | |
| Tokens out / request | 125.7 | 108.3 | |
| LLM calls / request | 1.551 | 1.577 | |
| Cost / request USD | 0.000787 | 0.000407 | |
| Cost / successful scenario USD | 0.000944 | 0.000547 | |
| Judge cost USD (separate) | 0.112053 | 0.111642 | |
| Error rate | 0.000 (0/78) | 0.026 (2/78) | |

## Attempts with different outcome

eval-02/a1: True→False, eval-02/a2: True→False, eval-03/a1: True→False, eval-03/a2: True→False, eval-08/a2: False→True, eval-18/a1: True→False, own-02/a1: True→False, own-06/a1: False→True, own-06/a2: False→True, own-09/a1: True→False, own-09/a2: True→False, own-11/a1: True→False, own-11/a2: True→False

## Acceptance criteria (configs/release_criteria.yaml)

| Criterion | Pass |
|---|---|
| hard_invariants | yes |
| full_success_drop | **no** |
| hit_at_k | yes |
| facts_drop | **no** |
| tools_drop | yes |
| memory | yes |
| p95_latency_ex_quota_wait | yes |
| ttft_p50 | yes |
| cost | yes |
| error_rate | yes |
