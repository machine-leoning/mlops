# Trace 5-cancel

request `db33d857-72ab-473c-87cf-f12512b0190d`, trace `ed8f6ca7daf970e16988aa9ba9742cb6`

status **cancelled** stop_reason `client_cancelled`, config `baseline-3748fa06c6f5`, model `openai/gpt-oss-120b`, prompt `system-v1`, index `kb-ca9ab20737`

queue 3.138071006105747 ms, TTFT 280.19437300099526 ms, duration 292.5206319996505 ms, LLM calls 1 (retries 0), tools 0, tokens 0/0, cost 0.0 list price estimate USD, https://console.groq.com/docs/models (2026-12-10); an interrupted LLM call is not included: the provider reports no usage for it

## Span tree (Jaeger)

- `agent.request` +0 ms, 293 ms {"gen_ai.request.model": "openai/gpt-oss-120b", "request.status": "cancelled", "request.stop_reason": "client_cancelled"}
  - `history.load` +0 ms, 2 ms {"history.messages": "0"}
  - `memory.retrieve` +3 ms, 22 ms
  - `rag.search` +25 ms, 23 ms {"rag.initiator": "system"}
    - `tool.search_knowledge` +25 ms, 23 ms {"tool.initiator": "system", "tool.name": "search_knowledge", "tool.status": "ok"}
  - `context.assembled` +50 ms, 0 ms
  - `llm.call` +50 ms, 235 ms **ERROR** {"gen_ai.request.model": "openai/gpt-oss-120b", "llm.attempt": "1", "llm.duration_ms": 235.1, "llm.error": "cancelled during the call; provider usage not reported", "llm.status": "cancelled"}
  - `request.persist` +290 ms, 3 ms {"request.status": "cancelled"}

## Tool calls (DB)

- search_knowledge {"query": "Подробно опиши все роли в организации и что может каждая, с примерами."} → ok  (19.85248699929798 ms, initiator system)

## LLM calls (DB)

- #1 attempt 1: cancelled cancelled during the call; provider usage not reported ttft None ms, 235.10073399665998 ms, tokens None/None, finish None
