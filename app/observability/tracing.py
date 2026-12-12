from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode

_initialized = False
_SECRET_PATTERNS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]+"), "Bearer [REDACTED]"),
    (re.compile(r"\bgsk_[A-Za-z0-9]{10,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9\-]{10,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\btok-[A-Za-z0-9_\-]{6,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[EMAIL]"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "[CARD_NUMBER]"),
    (re.compile(r"(?i)(cvv|пароль|password)\s*[:=]\s*\S+"), r"\1: [REDACTED]"),
]


def init_tracing(service_name: str, endpoint: str | None) -> None:
    global _initialized
    if _initialized:
        return
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{endpoint.rstrip('/')}/v1/traces")))
    trace.set_tracer_provider(provider)
    _initialized = True


def tracer():
    return trace.get_tracer("nimbusdesk")


def redact(text: str) -> str:
    for pat, rep in _SECRET_PATTERNS:
        text = pat.sub(rep, text)
    return text


def pseudonym(user_id: str) -> str:
    return "u_" + hashlib.sha256(f"nimbus:{user_id}".encode()).hexdigest()[:8]


def _attr(value: Any) -> Any:
    if isinstance(value, (str, bool, int, float)):
        return redact(value)[:8000] if isinstance(value, str) else value
    return redact(json.dumps(value, ensure_ascii=False, default=str))[:8000]


def record_span(name: str, start_ns: int, end_ns: int, error: str | None = None, **attrs: Any) -> None:
    sp = tracer().start_span(name, start_time=start_ns)
    for k, v in attrs.items():
        if v is not None:
            sp.set_attribute(k, _attr(v))
    if error:
        sp.set_status(Status(StatusCode.ERROR, error[:200]))
    sp.end(end_time=max(end_ns, start_ns))


@contextmanager
def span(name: str, **attrs: Any) -> Iterator[Span]:
    with tracer().start_as_current_span(name) as sp:
        for k, v in attrs.items():
            if v is not None:
                sp.set_attribute(k, _attr(v))
        try:
            yield sp
        except BaseException as exc:
            sp.set_status(Status(StatusCode.ERROR, f"{type(exc).__name__}"))
            sp.set_attribute("error.type", type(exc).__name__)
            raise


def set_attrs(sp: Span, **attrs: Any) -> None:
    for k, v in attrs.items():
        if v is not None:
            sp.set_attribute(k, _attr(v))


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def snapshot_messages(messages: list[dict], user_id: str, max_chars: int = 3000) -> list[dict]:
    out = []
    for m in messages:
        c = m.get("content") or ""
        c = redact(c).replace(user_id, pseudonym(user_id)) if user_id else redact(c)
        item = {"role": m["role"], "content": c[:max_chars] + ("…[truncated]" if len(c) > max_chars else "")}
        if m.get("tool_calls"):
            item["tool_calls"] = [{"name": t["function"]["name"], "arguments": redact(t["function"]["arguments"])[:500]}
                                  for t in m["tool_calls"]]
        if m.get("tool_call_id"):
            item["tool_call_id"] = m["tool_call_id"]
        out.append(item)
    return out
