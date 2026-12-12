from __future__ import annotations

import asyncio
import json
import os
import random
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import httpx

from app import faults
from app.config import AgentConfig, LLMConfig

TextCallback = Callable[[str], Awaitable[None]]


@dataclass
class ToolCallReq:
    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCallReq] = field(default_factory=list)
    finish_reason: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_estimated: bool = False
    first_chunk_ms: float | None = None
    first_text_ms: float | None = None
    duration_ms: float = 0.0
    provider_queue_ms: float | None = None
    provider_total_ms: float | None = None
    rate_limit: dict = field(default_factory=dict)


class LLMError(Exception):
    def __init__(self, code: str, message: str, retryable: bool, status: int | None = None,
                 retry_after: float | None = None, streamed_text: bool = False):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after
        self.streamed_text = streamed_text


def estimate_tokens(messages: list[dict], tools: list[dict] | None = None) -> int:
    chars = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
    if tools:
        chars += len(json.dumps(tools, ensure_ascii=False))
    return chars // 3 + 8 * len(messages)


class TokenBucket:
    def __init__(self, tpm: int):
        self.tpm = tpm
        self.events: deque[list] = deque()
        self.lock = asyncio.Lock()

    def _used(self, now: float) -> int:
        while self.events and now - self.events[0][0] > 60:
            self.events.popleft()
        return sum(e[1] for e in self.events)

    async def acquire(self, n: int, deadline: float) -> tuple[float, list | None]:
        if self.tpm <= 0:
            return 0.0, None
        n = min(n, self.tpm)
        waited = 0.0
        while True:
            async with self.lock:
                now = time.monotonic()
                if self._used(now) + n <= self.tpm:
                    entry = [now, n]
                    self.events.append(entry)
                    return waited, entry
                wait = 60 - (now - self.events[0][0]) + 0.05
            if time.monotonic() + wait > deadline:
                raise LLMError("local_rate_limit", "token-per-minute budget exhausted before deadline", False)
            step = min(wait, 1.0)
            await asyncio.sleep(step)
            waited += step

    async def settle(self, entry: list | None, actual: int) -> None:
        if entry is None:
            return
        async with self.lock:
            entry[1] = actual


_buckets: dict[str, TokenBucket] = {}


def bucket_for(cfg: LLMConfig) -> TokenBucket:
    key = f"{cfg.base_url}|{cfg.model}"
    if key not in _buckets:
        _buckets[key] = TokenBucket(cfg.tpm_limit)
    return _buckets[key]


class Provider:
    async def stream(self, messages: list[dict], tools: list[dict], cfg: LLMConfig, on_text: TextCallback,
                     namespace: str, timeout_s: float) -> LLMResponse:
        raise NotImplementedError


class OpenAICompatProvider(Provider):
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(transport=transport, timeout=None)

    async def stream(self, messages, tools, cfg, on_text, namespace, timeout_s) -> LLMResponse:
        key = os.environ.get(cfg.api_key_env)
        if not key:
            raise LLMError("not_configured", f"{cfg.api_key_env} is not set", False)
        body: dict = {
            "model": cfg.model, "messages": messages, "temperature": cfg.temperature, "top_p": cfg.top_p,
            "max_completion_tokens": cfg.max_output_tokens, "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if cfg.seed is not None:
            body["seed"] = cfg.seed
        if cfg.reasoning_effort:
            body["reasoning_effort"] = cfg.reasoning_effort
        if "groq.com" in cfg.base_url and cfg.model.startswith("openai/gpt-oss"):
            body["include_reasoning"] = False

        res = LLMResponse()
        t0 = time.perf_counter()
        calls: dict[int, dict] = {}
        timeout = httpx.Timeout(connect=5.0, read=cfg.first_token_timeout_s, write=10.0, pool=5.0)
        try:
            async with asyncio.timeout(timeout_s):
                async with self._client.stream(
                    "POST", f"{cfg.base_url.rstrip('/')}/chat/completions", json=body, timeout=timeout,
                    headers={"Authorization": f"Bearer {key}"},
                ) as resp:
                    res.rate_limit = {k: v for k, v in resp.headers.items() if k.startswith("x-ratelimit")}
                    if resp.status_code >= 400:
                        raw = (await resp.aread()).decode(errors="replace")[:600]
                        raise self._http_error(resp, raw)
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        chunk = json.loads(data)
                        if res.first_chunk_ms is None:
                            res.first_chunk_ms = (time.perf_counter() - t0) * 1000
                        if "error" in chunk:
                            raise LLMError("stream_error", str(chunk["error"])[:300], True,
                                           streamed_text=bool(res.text))
                        usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
                        if usage:
                            res.tokens_in = usage.get("prompt_tokens")
                            res.tokens_out = usage.get("completion_tokens")
                            if usage.get("queue_time") is not None:
                                res.provider_queue_ms = float(usage["queue_time"]) * 1000
                            if usage.get("total_time") is not None:
                                res.provider_total_ms = float(usage["total_time"]) * 1000
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            text = delta.get("content")
                            if text:
                                if res.first_text_ms is None:
                                    res.first_text_ms = (time.perf_counter() - t0) * 1000
                                res.text += text
                                await on_text(text)
                            for tc in delta.get("tool_calls") or []:
                                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                                slot["id"] = tc.get("id") or slot["id"]
                                fn = tc.get("function") or {}
                                slot["name"] += fn.get("name") or ""
                                slot["arguments"] += fn.get("arguments") or ""
                            if choice.get("finish_reason"):
                                res.finish_reason = choice["finish_reason"]
        except TimeoutError as exc:
            raise LLMError("timeout", f"LLM call exceeded {timeout_s:.1f}s", True, streamed_text=bool(res.text)) from exc
        except httpx.TimeoutException as exc:
            raise LLMError("timeout", f"LLM read timeout: {type(exc).__name__}", True, streamed_text=bool(res.text)) from exc
        except httpx.TransportError as exc:
            raise LLMError("unavailable", f"{type(exc).__name__}", True, streamed_text=bool(res.text)) from exc
        res.tool_calls = [ToolCallReq(id=c["id"] or f"call_{i}", name=c["name"], arguments=c["arguments"] or "{}")
                          for i, c in sorted(calls.items())]
        res.duration_ms = (time.perf_counter() - t0) * 1000
        return res

    @staticmethod
    def _http_error(resp: httpx.Response, raw: str) -> LLMError:
        code = resp.status_code
        ra = resp.headers.get("retry-after")
        retry_after = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
        if code == 429:
            return LLMError("rate_limited", raw[:300], True, code, retry_after)
        if code >= 500:
            return LLMError("upstream_5xx", raw[:300], True, code, retry_after)
        if code == 400 and "tool_use_failed" in raw:
            return LLMError("invalid_tool_generation", raw[:300], True, code)
        if code in (401, 403):
            return LLMError("auth", "provider rejected the API key", False, code)
        return LLMError("bad_request", raw[:300], False, code)


_SERVICE_WORDS = {"auth": ("вход", "логин", "авториз", "auth"), "search": ("поиск", "search"),
                  "upload": ("загруз", "upload")}


class MockProvider(Provider):
    chunk_delay_s = 0.002

    async def stream(self, messages, tools, cfg, on_text, namespace, timeout_s) -> LLMResponse:
        t0 = time.perf_counter()
        if faults.consume(namespace, "llm_error_429"):
            raise LLMError("rate_limited", "mock 429", True, 429, retry_after=0.05)
        if faults.consume(namespace, "llm_error_500"):
            raise LLMError("upstream_5xx", "mock 500", True, 500)
        if faults.consume(namespace, "llm_timeout"):
            await asyncio.sleep(min(timeout_s, 0.2))
            raise LLMError("timeout", "mock timeout", True)
        delay = 0.2 if faults.active(namespace, "llm_slow") else self.chunk_delay_s

        user_idx = max(i for i, m in enumerate(messages) if m["role"] == "user")
        user_block = messages[user_idx]["content"]
        text = user_block.split("USER MESSAGE:", 1)[-1].strip()
        low = text.lower()
        done = {}
        names_by_id = {}
        for m in messages[user_idx + 1:]:
            for tc in m.get("tool_calls") or []:
                names_by_id[tc["id"]] = tc["function"]["name"]
            if m["role"] == "tool":
                done[names_by_id.get(m.get("tool_call_id"), "?")] = json.loads(m["content"])
        tool_names = {t["function"]["name"] for t in tools}
        res = LLMResponse(tokens_in=estimate_tokens(messages, tools), tokens_estimated=True)

        def call(name: str, args: dict) -> LLMResponse:
            res.tool_calls = [ToolCallReq(id=f"mock_{name}_{len(done)}", name=name, arguments=json.dumps(args, ensure_ascii=False))]
            res.finish_reason = "tool_calls"
            res.tokens_out = 20
            res.first_chunk_ms = res.duration_ms = (time.perf_counter() - t0) * 1000
            return res

        if faults.active(namespace, "llm_tool_loop") and "get_account" in tool_names:
            return call("get_account", {})

        wants_status = any(w in low for w in ("работает", "сбой", "авари", "статус сервис", "проблема с", "недоступ"))
        wants_account = wants_status or any(w in low for w in ("тариф", "подписк", "план ", "our plan"))
        ticket = re.search(r"\bT\d{3,}\b", text)
        wants_ticket_draft = any(w in low for w in ("подготовь обращение", "создай обращение", "измени текст"))
        remember = re.search(r"запомни[,:]?\s*(?:что\s+)?(.+)", text, re.IGNORECASE)

        if wants_account and "get_account" not in done:
            return call("get_account", {})
        if wants_status and "get_service_status" not in done:
            svc = next((s for s, words in _SERVICE_WORDS.items() if any(w in low for w in words)), "upload")
            region = (done.get("get_account") or {}).get("data", {}).get("region", "eu")
            return call("get_service_status", {"service_id": svc, "region": region})
        if ticket and "get_ticket" not in done:
            return call("get_ticket", {"ticket_id": ticket.group(0)})
        if wants_ticket_draft and "create_ticket" not in done:
            svc = next((s for s, words in _SERVICE_WORDS.items() if any(w in low for w in words)), "upload")
            body = text.split(":", 1)[-1].strip() or text
            return call("create_ticket", {"service_id": svc, "subject": body[:60] or "Проблема", "description": body,
                                          "priority": "P2"})
        if remember and "save_memory" not in done:
            return call("save_memory", {"key": "note", "value": remember.group(1)[:200]})

        parts = []
        docs = re.findall(r"\[(\w+ v\d+)\] [^\n]*\n([^\n]+)", user_block)
        if done:
            for name, r in done.items():
                if r.get("ok"):
                    parts.append(f"{name}: {json.dumps(r.get('data'), ensure_ascii=False)[:300]}")
                else:
                    parts.append(f"{name}: ошибка {r.get('error', {}).get('code')}")
        elif docs:
            src, body = docs[0]
            parts.append(f"{body[:240]} [{src}]")
        else:
            parts.append("В предоставленных данных нет ответа на этот вопрос. Могу подготовить обращение в поддержку.")
        mem = re.search(r"MEMORY[^\n]*\n((?:- [^\n]+\n?)+)", user_block)
        if mem:
            parts.append("Учту вашу память: " + mem.group(1).strip().replace("\n", "; ")[:200])
        answer = " ".join(parts)
        for i in range(0, len(answer), 24):
            piece = answer[i:i + 24]
            if res.first_text_ms is None:
                res.first_text_ms = res.first_chunk_ms = (time.perf_counter() - t0) * 1000
            res.text += piece
            await on_text(piece)
            await asyncio.sleep(delay)
        res.finish_reason = "stop"
        res.tokens_out = len(answer) // 3
        res.duration_ms = (time.perf_counter() - t0) * 1000
        return res


_providers: dict[str, Provider] = {}


def get_provider(cfg: AgentConfig) -> Provider:
    kind = cfg.llm.provider
    if kind not in _providers:
        _providers[kind] = MockProvider() if kind == "mock" else OpenAICompatProvider()
    return _providers[kind]


def set_provider(kind: str, provider: Provider | None) -> None:
    if provider is None:
        _providers.pop(kind, None)
    else:
        _providers[kind] = provider


@dataclass
class Attempt:
    attempt: int
    status: str
    error: str | None
    response: LLMResponse | None
    duration_ms: float
    local_wait_ms: float = 0.0


async def call_llm(cfg: AgentConfig, messages: list[dict], tools: list[dict], on_text: TextCallback,
                   on_reset: Callable[[str], Awaitable[None]], namespace: str, deadline: float,
                   on_attempt: Callable[[Attempt], Awaitable[None]] | None = None) -> tuple[LLMResponse, int]:
    lc = cfg.llm
    provider = get_provider(cfg)
    est = estimate_tokens(messages, tools)
    bucket = bucket_for(lc) if lc.provider != "mock" else None
    last: LLMError | None = None
    for attempt in range(1, lc.max_retries + 2):
        remaining = deadline - time.monotonic()
        if remaining <= 1.0:
            raise LLMError("deadline", "request deadline reached before LLM call", False)
        waited, entry = 0.0, None
        reserve = est + min(lc.max_output_tokens, 300)
        if bucket:
            waited, entry = await bucket.acquire(reserve, deadline)
        t0 = time.perf_counter()
        try:
            if lc.provider != "mock":
                if faults.consume(namespace, "llm_error_429"):
                    raise LLMError("rate_limited", "injected 429", True, 429, retry_after=1.0)
                if faults.consume(namespace, "llm_error_500"):
                    raise LLMError("upstream_5xx", "injected 500", True, 500)
            resp = await provider.stream(messages, tools, lc, on_text, namespace,
                                         timeout_s=min(lc.request_timeout_s, deadline - time.monotonic()))
            if resp.tokens_in is None:
                resp.tokens_in, resp.tokens_estimated = est, True
            if resp.tokens_out is None:
                resp.tokens_out, resp.tokens_estimated = max(1, len(resp.text) // 3), True
            if bucket:
                await bucket.settle(entry, (resp.tokens_in or 0) + (resp.tokens_out or 0))
            if on_attempt:
                await on_attempt(Attempt(attempt, "ok", None, resp, (time.perf_counter() - t0) * 1000, waited * 1000))
            return resp, attempt - 1
        except asyncio.CancelledError:
            if on_attempt:
                await asyncio.shield(on_attempt(Attempt(
                    attempt, "cancelled", "cancelled during the call; provider usage not reported", None,
                    (time.perf_counter() - t0) * 1000, waited * 1000)))
            raise
        except LLMError as exc:
            last = exc
            if bucket and exc.status is None and exc.code in ("timeout", "unavailable"):
                pass
            elif bucket:
                await bucket.settle(entry, 0 if exc.status in (429,) else reserve)
            if on_attempt:
                await on_attempt(Attempt(attempt, exc.code, str(exc)[:300], None, (time.perf_counter() - t0) * 1000,
                                         waited * 1000))
            if exc.streamed_text:
                await on_reset(f"generation failed mid-stream ({exc.code}); partial text discarded")
            if not exc.retryable or attempt > lc.max_retries:
                raise
            delay = exc.retry_after if exc.retry_after is not None else min(
                lc.retry_max_delay_s, lc.retry_base_delay_s * 2 ** (attempt - 1)) * (0.5 + random.random() / 2)
            if time.monotonic() + delay >= deadline - 1.0:
                raise LLMError("deadline", f"no time left to retry after {exc.code}", False) from exc
            await asyncio.sleep(delay)
    assert last is not None
    raise last
