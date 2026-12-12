from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from app.agent.context import build_messages
from app.agent.llm import Attempt, LLMError, call_llm, estimate_tokens
from app.agent.state import BudgetExceeded, RequestContext
from app.db.models import LLMCallLog
from app.db.session import session_factory
from app.memory.service import MemoryService
from app.observability.tracing import record_span, set_attrs, snapshot_messages, span
from app.tools import registry
from app.tools.schemas import openai_tools

CITATION = re.compile(r"\[([a-z0-9_]+) v(\d+)\]")
MODEL_TOOLS = ["search_knowledge", "get_account", "get_service_status", "get_ticket", "create_ticket", "save_memory"]


@dataclass
class AgentOutcome:
    status: str
    stop_reason: str
    answer: str
    partial: bool
    sources: list[dict] = field(default_factory=list)
    message: str | None = None
    context_report: dict | None = None


def extract_sources(answer: str, retrieved: list[dict]) -> list[dict]:
    by_src = {(h["document_id"], h["version"]): h for h in retrieved}
    out, seen = [], set()
    for doc, ver in CITATION.findall(answer):
        key = (doc, int(ver))
        if key in seen:
            continue
        seen.add(key)
        h = by_src.get(key)
        out.append({"document_id": doc, "version": int(ver), "retrieved": h is not None,
                    "chunk_id": h["chunk_id"] if h else None, "score": h["score"] if h else None})
    return out


async def run_agent(ctx: RequestContext, history: list[dict]) -> AgentOutcome:
    cfg = ctx.cfg
    ident = ctx.identity
    answer_parts = ctx.answer_parts
    attempt_text = ctx.attempt_text

    async def on_text(t: str) -> None:
        if ctx.first_text_at is None and t.strip():
            ctx.first_text_at = time.monotonic()
        attempt_text.append(t)
        await ctx.emit("delta", {"text": t})

    async def on_reset(reason: str) -> None:
        attempt_text.clear()
        await ctx.emit("answer_reset", {"reason": reason, "kept_text": "".join(answer_parts)})

    partial_text = ctx.partial_text

    await ctx.emit("status", {"stage": "memory"})
    with span("memory.retrieve") as sp:
        memories, mem_trace = await MemoryService(cfg).retrieve(ident.namespace, ident.user_id, ctx.user_text)
        set_attrs(sp, **{"memory.trace": mem_trace})

    hits: list[dict] = []
    docs_note = None
    if cfg.retrieval.prefetch:
        await ctx.emit("status", {"stage": "retrieval"})
        with span("rag.search", **{"rag.initiator": "system"}):
            env = await registry.execute(ctx, "search_knowledge", {"query": ctx.user_text[:300]}, initiator="system")
        if env["ok"]:
            hits = env["data"]["hits"]
        else:
            docs_note = "documentation search is unavailable right now; do not answer documentation questions from memory"
            await ctx.emit("warning", {"code": env["error"]["code"], "message": "knowledge base unavailable"})
    retrieved_hits = list(hits)

    tools = openai_tools(MODEL_TOOLS)
    try:
        messages, report = build_messages(cfg, ident, ctx.user_text, history, memories, hits, docs_note, tools)
    except BudgetExceeded as exc:
        return AgentOutcome("limit_exceeded", exc.reason, "", False, message=exc.message)

    with span("context.assembled", **{"context.report": report}):
        pass

    try:
        while True:
            if ctx.llm_calls >= cfg.budget.max_llm_calls:
                raise BudgetExceeded("max_llm_calls", f"LLM call budget ({cfg.budget.max_llm_calls}) exhausted")
            if ctx.remaining() <= 1.0:
                raise BudgetExceeded("deadline", f"Request time budget ({cfg.budget.max_request_seconds}s) exhausted")
            est = estimate_tokens(messages, tools)
            if est > cfg.context.max_input_tokens * 1.5:
                raise BudgetExceeded("context_budget", f"Input grew to ~{est} tokens (estimate) during tool use")

            ctx.llm_calls += 1
            ctx.llm_seq += 1
            seq = ctx.llm_seq
            attempt_text.clear()
            await ctx.emit("status", {"stage": "llm", "call": seq})
            snapshot = snapshot_messages(messages, ident.user_id)

            async def on_attempt(a: Attempt, seq=seq, snapshot=snapshot) -> None:
                r = a.response
                cost = None
                if a.attempt > 1:
                    ctx.llm_retries += 1
                if a.status == "cancelled":
                    ctx.usage_unknown = True
                if r is not None:
                    cost = ((r.tokens_in or 0) * cfg.pricing.input_per_mtok
                            + (r.tokens_out or 0) * cfg.pricing.output_per_mtok) / 1e6
                    ctx.tokens_in += r.tokens_in or 0
                    ctx.tokens_out += r.tokens_out or 0
                    ctx.tokens_estimated = ctx.tokens_estimated or r.tokens_estimated
                    ctx.cost_usd += cost
                params = {"temperature": cfg.llm.temperature, "top_p": cfg.llm.top_p, "seed": cfg.llm.seed,
                          "max_output_tokens": cfg.llm.max_output_tokens, "reasoning_effort": cfg.llm.reasoning_effort,
                          "tools": [t["function"]["name"] for t in tools], "local_tpm_wait_ms": round(a.local_wait_ms, 1)}
                end_ns = time.time_ns()
                start_ns = end_ns - int(a.duration_ms * 1e6)
                if a.local_wait_ms > 0:
                    record_span("llm.local_tpm_wait", start_ns - int(a.local_wait_ms * 1e6), start_ns,
                                **{"llm.local_tpm_wait_ms": round(a.local_wait_ms, 1)})
                record_span("llm.call", start_ns, end_ns, error=a.error if a.status != "ok" else None, **{
                    "gen_ai.system": cfg.llm.provider, "gen_ai.request.model": cfg.llm.model,
                    "gen_ai.prompt.version": cfg.prompt.version, "llm.seq": seq, "llm.attempt": a.attempt,
                    "llm.status": a.status, "llm.error": a.error, "gen_ai.request.params": params,
                    "gen_ai.usage.input_tokens": r.tokens_in if r else None,
                    "gen_ai.usage.output_tokens": r.tokens_out if r else None,
                    "llm.tokens_estimated": r.tokens_estimated if r else None,
                    "llm.ttft_ms": r.first_chunk_ms if r else None, "llm.first_text_ms": r.first_text_ms if r else None,
                    "llm.duration_ms": round(a.duration_ms, 1),
                    "llm.provider_queue_ms": r.provider_queue_ms if r else None,
                    "llm.provider_total_ms": r.provider_total_ms if r else None,
                    "llm.cost_usd": cost, "llm.cost_currency": cfg.pricing.currency,
                    "llm.finish_reason": r.finish_reason if r else None,
                    "llm.tool_calls": [t.name for t in r.tool_calls] if r else None,
                    "llm.rate_limit": r.rate_limit if r else None,
                    "llm.context_snapshot": snapshot if a.attempt == 1 else None,
                })
                async with session_factory()() as s:
                    s.add(LLMCallLog(
                        request_id=ctx.request_id, seq=seq, attempt=a.attempt, model=cfg.llm.model,
                        prompt_version=cfg.prompt.version, params=params, status=a.status, error=a.error,
                        finish_reason=r.finish_reason if r else None, tokens_in=r.tokens_in if r else None,
                        tokens_out=r.tokens_out if r else None, tokens_estimated=bool(r and r.tokens_estimated),
                        ttft_ms=r.first_chunk_ms if r else None, duration_ms=a.duration_ms,
                        provider_queue_ms=r.provider_queue_ms if r else None,
                        provider_total_ms=r.provider_total_ms if r else None, cost_usd=cost,
                        context_snapshot={"messages": snapshot} if a.attempt == 1 else None,
                    ))
                    await s.commit()

            try:
                resp, _ = await call_llm(cfg, messages, tools, on_text, on_reset, ident.namespace,
                                               ctx.deadline, on_attempt)
            except LLMError as exc:
                if exc.code in ("deadline", "local_rate_limit"):
                    raise BudgetExceeded(exc.code, f"Stopped: {exc.message}") from exc
                return AgentOutcome("failed", f"llm_{exc.code}", partial_text(), bool(partial_text()),
                                    message=f"The language model is unavailable ({exc.code}). Please retry later.")
            answer_parts.append(resp.text)
            attempt_text.clear()

            if not resp.tool_calls:
                break

            messages.append({
                "role": "assistant", "content": resp.text or "",
                "tool_calls": [{"id": tc.id, "type": "function",
                                "function": {"name": tc.name, "arguments": tc.arguments}} for tc in resp.tool_calls],
            })
            for tc in resp.tool_calls:
                await ctx.emit("tool_call", {"name": tc.name, "arguments": tc.arguments[:500]})
                env = await registry.execute(ctx, tc.name, tc.arguments, initiator="model")
                if tc.name == "search_knowledge" and env.get("ok"):
                    retrieved_hits.extend(env["data"]["hits"])
                await ctx.emit("tool_result", {"name": tc.name, "ok": env["ok"],
                                               "error": (env.get("error") or {}).get("code")})
                messages.append({"role": "tool", "tool_call_id": tc.id,
                                 "content": json.dumps(env, ensure_ascii=False)[:6000]})
    except BudgetExceeded as exc:
        return AgentOutcome("limit_exceeded", exc.reason, partial_text(), bool(partial_text()),
                            message=f"Request stopped by a limit: {exc.message}. Rephrase or split the question.",
                            context_report=report)

    answer = "".join(answer_parts).strip()
    if not answer:
        return AgentOutcome("failed", "empty_answer", "", False, message="The model returned an empty answer.",
                            context_report=report)
    sources = extract_sources(answer, retrieved_hits)
    return AgentOutcome("completed", "answer", answer, False, sources=sources, context_report=report)
