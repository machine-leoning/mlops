# Trace 3-recovery_429

request `368abf4e-100f-4087-87c0-c1df1d9e1130`, trace `633f6ffa29508493078da159bdb9d7a3`

status **completed** stop_reason `answer`, config `baseline-3748fa06c6f5`, model `openai/gpt-oss-120b`, prompt `system-v1`, index `kb-ca9ab20737`

queue 3.457038998021744 ms, TTFT 59965.66656399955 ms, duration 60064.71712199709 ms, LLM calls 1 (retries 1), tools 0, tokens 1360/50, cost 0.0004843 list price estimate USD, https://console.groq.com/docs/models (2026-12-10)

## Span tree (Jaeger)

- `agent.request` +0 ms, 60067 ms {"gen_ai.request.model": "openai/gpt-oss-120b", "request.status": "completed", "request.stop_reason": "answer"}
  - `history.load` +0 ms, 2 ms {"history.messages": "0"}
  - `memory.retrieve` +2 ms, 20 ms
  - `rag.search` +22 ms, 23 ms {"rag.initiator": "system"}
    - `tool.search_knowledge` +22 ms, 23 ms {"tool.initiator": "system", "tool.name": "search_knowledge", "tool.status": "ok"}
  - `context.assembled` +46 ms, 0 ms
  - `llm.local_tpm_wait` +67 ms, 58666 ms
  - `llm.call` +58733 ms, 0 ms **ERROR** {"gen_ai.request.model": "openai/gpt-oss-120b", "llm.attempt": "1", "llm.duration_ms": 0, "llm.error": "rate_limited: injected 429", "llm.status": "rate_limited"}
  - `llm.call` +59738 ms, 319 ms {"gen_ai.request.model": "openai/gpt-oss-120b", "gen_ai.usage.input_tokens": "1360", "gen_ai.usage.output_tokens": "50", "llm.attempt": "2", "llm.duration_ms": 319.1, "llm.finish_reason": "stop", "llm.provider_queue_ms": 17.777738000000003, "llm.status": "ok", "llm.tool_calls": "[]", "llm.ttft_ms": 170.32423600176116}
  - `request.persist` +60062 ms, 6 ms {"request.status": "completed"}

## Tool calls (DB)

- search_knowledge {"query": "Сколько дней хранятся удалённые файлы в корзине на тарифе Team?"} → ok  (18.48499599873321 ms, initiator system)

## LLM calls (DB)

- #1 attempt 1: rate_limited rate_limited: injected 429 ttft None ms, 0.03477500285953283 ms, tokens None/None, finish None
- #1 attempt 2: ok  ttft 170.32423600176116 ms, 319.0512720029801 ms, tokens 1360/50, finish stop
