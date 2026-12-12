# Trace 1-normal

request `4ed22392-05dd-43d2-a5c8-ff11817a2230`, trace `1c54ca784c4ed6be9f58d57b3a4248d3`

status **completed** stop_reason `answer`, config `baseline-3748fa06c6f5`, model `openai/gpt-oss-120b`, prompt `system-v1`, index `kb-ca9ab20737`

queue 13.654740003403276 ms, TTFT 376.61617200501496 ms, duration 482.7682579998509 ms, LLM calls 1 (retries 0), tools 0, tokens 1381/78, cost 0.00051111 list price estimate USD, https://console.groq.com/docs/models (2026-12-10)

## Span tree (Jaeger)

- `agent.request` +0 ms, 480 ms {"gen_ai.request.model": "openai/gpt-oss-120b", "request.status": "completed", "request.stop_reason": "answer"}
  - `history.load` +0 ms, 4 ms {"history.messages": "0"}
  - `memory.retrieve` +4 ms, 60 ms
  - `rag.search` +65 ms, 25 ms {"rag.initiator": "system"}
    - `tool.search_knowledge` +65 ms, 25 ms {"tool.initiator": "system", "tool.name": "search_knowledge", "tool.status": "ok"}
  - `context.assembled` +91 ms, 0 ms
  - `llm.call` +106 ms, 357 ms {"gen_ai.request.model": "openai/gpt-oss-120b", "gen_ai.usage.input_tokens": "1381", "gen_ai.usage.output_tokens": "78", "llm.attempt": "1", "llm.duration_ms": 357.2, "llm.finish_reason": "stop", "llm.provider_queue_ms": 18.192429999999998, "llm.status": "ok", "llm.tool_calls": "[]", "llm.ttft_ms": 178.3122690030723}
  - `request.persist` +469 ms, 11 ms {"request.status": "completed"}

## Tool calls (DB)

- search_knowledge {"query": "Можно ли загрузить файл размером 900 МиБ на тарифе Team?"} → ok  (19.72236899746349 ms, initiator system)

## LLM calls (DB)

- #1 attempt 1: ok  ttft 178.3122690030723 ms, 357.1635789994616 ms, tokens 1381/78, finish stop
