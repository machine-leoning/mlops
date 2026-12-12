from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from opentelemetry import trace
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.agent.runner import AgentOutcome, run_agent
from app.agent.state import Identity, RequestContext
from app.config import get_agent_config
from app.db.models import AgentRequest, Conversation, Message
from app.db.session import session_factory
from app.memory.conversations import get_conversation, get_history
from app.observability.tracing import pseudonym, set_attrs, span, tracer
from app.rag.indexer import collection_name, current_index_version


@dataclass
class Rejected:
    status: int
    body: dict


@dataclass
class Replay:
    request: AgentRequest


@dataclass
class Started:
    request_id: UUID
    queue: asyncio.Queue
    task: asyncio.Task


class Orchestrator:
    def __init__(self) -> None:
        self.running: dict[UUID, asyncio.Task] = {}
        self._sem: asyncio.Semaphore | None = None
        self._sem_size = 0

    def semaphore(self, size: int) -> asyncio.Semaphore:
        if self._sem is None or self._sem_size != size:
            self._sem, self._sem_size = asyncio.Semaphore(size), size
        return self._sem

    async def recover_after_restart(self) -> int:
        async with session_factory()() as s:
            res = await s.execute(update(AgentRequest).where(AgentRequest.status == "running").values(
                status="failed", stop_reason="interrupted_by_restart", finished_at=func.now(),
                answer_is_partial=AgentRequest.answer_text.is_not(None)))
            await s.commit()
            return res.rowcount or 0

    async def start(self, ident: Identity, conversation_id: UUID, text: str, idem_key: str | None,
                    received_at: float) -> Rejected | Replay | Started:
        cfg = get_agent_config()
        if not text.strip():
            return Rejected(422, {"error": "empty_message"})
        if len(text) > cfg.budget.max_user_message_chars:
            return Rejected(413, {"error": "message_too_long", "limit_chars": cfg.budget.max_user_message_chars})
        if idem_key is not None and not (1 <= len(idem_key) <= 200):
            return Rejected(400, {"error": "invalid_idempotency_key"})
        h = hashlib.sha256(text.encode()).hexdigest()
        index_version = await current_index_version(collection_name(cfg.retrieval.collection))
        async with session_factory()() as s:
            await get_conversation(s, conversation_id, ident.namespace, ident.user_id)
            attempt = 1
            if idem_key:
                prev = await s.scalar(select(AgentRequest).where(
                    AgentRequest.namespace == ident.namespace, AgentRequest.user_id == ident.user_id,
                    AgentRequest.conversation_id == conversation_id, AgentRequest.idempotency_key == idem_key,
                ).order_by(AgentRequest.attempt.desc()).limit(1))
                if prev is not None:
                    if prev.input_hash != h:
                        return Rejected(422, {"error": "idempotency_key_reused",
                                              "message": "This key was used for a different message"})
                    if prev.status == "completed":
                        return Replay(prev)
                    if prev.status == "running":
                        return Rejected(409, {"error": "request_in_progress", "request_id": str(prev.id)})
                    attempt = prev.attempt + 1
            req = AgentRequest(
                id=uuid4(), namespace=ident.namespace, conversation_id=conversation_id, user_id=ident.user_id,
                tenant_id=ident.tenant_id, idempotency_key=idem_key, attempt=attempt, input_hash=h, input_text=text,
                status="running", config_name=cfg.name, config_version=cfg.config_version,
                prompt_version=cfg.prompt.version, model=cfg.llm.model, index_version=index_version,
                manifest=cfg.manifest(), answer_is_partial=False, llm_calls=0, llm_retries=0, tool_calls=0,
                tokens_in=0, tokens_out=0, tokens_estimated=False,
            )
            s.add(req)
            try:
                await s.commit()
            except IntegrityError:
                await s.rollback()
                busy = await s.scalar(select(AgentRequest.id).where(
                    AgentRequest.conversation_id == conversation_id, AgentRequest.status == "running"))
                return Rejected(409, {"error": "conversation_busy",
                                      "message": "Another request of this conversation is still running",
                                      "running_request_id": str(busy) if busy else None})
        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(self._run(req.id, ident, conversation_id, text, queue, received_at))
        self.running[req.id] = task
        task.add_done_callback(lambda _t, rid=req.id: self.running.pop(rid, None))
        return Started(req.id, queue, task)

    async def cancel(self, ident: Identity, request_id: UUID) -> Rejected:
        async with session_factory()() as s:
            req = await s.scalar(select(AgentRequest).where(
                AgentRequest.id == request_id, AgentRequest.namespace == ident.namespace,
                AgentRequest.user_id == ident.user_id))
            if req is None:
                return Rejected(404, {"error": "request_not_found"})
            if req.status != "running":
                return Rejected(409, {"error": "not_running", "status": req.status})
        task = self.running.get(request_id)
        if task is not None:
            task.cancel()
            return Rejected(202, {"status": "cancelling", "request_id": str(request_id)})
        async with session_factory()() as s:
            await s.execute(update(AgentRequest).where(AgentRequest.id == request_id, AgentRequest.status == "running")
                            .values(status="cancelled", stop_reason="cancelled_orphan", finished_at=func.now()))
            await s.commit()
        return Rejected(200, {"status": "cancelled", "request_id": str(request_id)})

    async def _run(self, request_id: UUID, ident: Identity, conversation_id: UUID, text: str,
                   queue: asyncio.Queue, received_at: float) -> None:
        cfg = get_agent_config()

        async def emit(event: str, data: dict) -> None:
            await queue.put((event, data))

        ctx = RequestContext(request_id=request_id, conversation_id=conversation_id, identity=ident, cfg=cfg,
                             user_text=text, emit=emit, started=received_at)
        ctx.deadline = received_at + cfg.budget.max_request_seconds
        outcome: AgentOutcome | None = None
        queue_ms = None
        with tracer().start_as_current_span("agent.request") as root:
            trace_id = format(root.get_span_context().trace_id, "032x")
            set_attrs(root, **{"request.id": str(request_id), "conversation.id": str(conversation_id),
                               "user.pseudonym": pseudonym(ident.user_id), "tenant.id": ident.tenant_id,
                               "user.role": ident.role, "namespace": ident.namespace,
                               "config.name": cfg.name, "config.version": cfg.config_version,
                               "prompt.version": cfg.prompt.version, "gen_ai.request.model": cfg.llm.model})
            await emit("meta", {"request_id": str(request_id), "conversation_id": str(conversation_id),
                                "config": cfg.name, "config_version": cfg.config_version, "trace_id": trace_id})
            sem = self.semaphore(cfg.budget.max_concurrent_requests)
            try:
                try:
                    await asyncio.wait_for(sem.acquire(), timeout=min(cfg.budget.queue_timeout_s, ctx.remaining()))
                except TimeoutError:
                    outcome = AgentOutcome("failed", "overloaded", "", False,
                                           message="Server is at its concurrency limit; retry later.")
                else:
                    queue_ms = (time.monotonic() - received_at) * 1000
                    try:
                        with span("history.load") as sp:
                            async with session_factory()() as s:
                                hist = await get_history(s, conversation_id, ident.namespace, ident.user_id, limit=20)
                            history = [{"role": m.role, "content": m.content} for m in hist]
                            set_attrs(sp, **{"history.messages": len(history)})
                        outcome = await run_agent(ctx, history)
                    finally:
                        sem.release()
            except asyncio.CancelledError:
                partial = ctx.partial_text()
                outcome = AgentOutcome("cancelled", "client_cancelled", partial, bool(partial),
                                       message="Request was cancelled; partial output was not saved to history.")
                root.set_attribute("request.cancelled", True)
            except Exception as exc:
                outcome = AgentOutcome("failed", "internal_error", "", False,
                                       message=f"Internal error ({type(exc).__name__}).")
                root.record_exception(exc)
            duration_ms = (time.monotonic() - received_at) * 1000
            ttft_ms = (ctx.first_text_at - received_at) * 1000 if ctx.first_text_at else None
            with span("request.persist", **{"request.status": outcome.status}):
                await asyncio.shield(self._finalize(request_id, ident, conversation_id, text, outcome, ctx,
                                                    trace_id, queue_ms, ttft_ms, duration_ms))
            set_attrs(root, **{"request.status": outcome.status, "request.stop_reason": outcome.stop_reason,
                               "request.ttft_ms": ttft_ms, "request.duration_ms": round(duration_ms, 1),
                               "request.llm_calls": ctx.llm_calls, "request.tool_calls": ctx.tool_calls,
                               "request.tokens_in": ctx.tokens_in, "request.tokens_out": ctx.tokens_out,
                               "request.cost_usd": round(ctx.cost_usd, 8)})
            if outcome.status != "completed":
                root.set_status(trace.Status(trace.StatusCode.ERROR if outcome.status == "failed" else trace.StatusCode.UNSET,
                                             outcome.stop_reason))
        await emit("done", {
            "request_id": str(request_id), "status": outcome.status, "stop_reason": outcome.stop_reason,
            "answer": outcome.answer if outcome.status == "completed" else None, "message": outcome.message,
            "sources": outcome.sources, "proposals": ctx.proposals, "config": cfg.name,
            "config_version": cfg.config_version, "trace_id": trace_id,
            "usage": {"llm_calls": ctx.llm_calls, "llm_retries": ctx.llm_retries, "tool_calls": ctx.tool_calls,
                      "tokens_in": ctx.tokens_in, "tokens_out": ctx.tokens_out,
                      "tokens_estimated": ctx.tokens_estimated, "cost_usd": round(ctx.cost_usd, 8),
                      "currency": cfg.pricing.currency},
            "timings": {"ttft_ms": ttft_ms, "duration_ms": duration_ms, "queue_ms": queue_ms},
        })

    async def _finalize(self, request_id: UUID, ident: Identity, conversation_id: UUID, text: str,
                        outcome: AgentOutcome, ctx: RequestContext, trace_id: str, queue_ms, ttft_ms,
                        duration_ms) -> None:
        cfg = ctx.cfg
        async with session_factory()() as s:
            req = await s.get(AgentRequest, request_id, with_for_update=True)
            if outcome.status == "completed":
                conv = await s.scalar(select(Conversation).where(Conversation.id == conversation_id).with_for_update())
                last = await s.scalar(select(func.coalesce(func.max(Message.seq), 0))
                                      .where(Message.conversation_id == conversation_id))
                s.add_all([
                    Message(conversation_id=conversation_id, seq=last + 1, role="user", content=text, request_id=request_id),
                    Message(conversation_id=conversation_id, seq=last + 2, role="assistant", content=outcome.answer,
                            request_id=request_id),
                ])
                conv.updated_at = func.now()
            req.status = outcome.status
            req.stop_reason = outcome.stop_reason
            req.error = outcome.message if outcome.status != "completed" else None
            req.answer_text = outcome.answer or None
            req.answer_is_partial = outcome.status != "completed" and bool(outcome.answer)
            req.sources = outcome.sources
            req.llm_calls, req.llm_retries, req.tool_calls = ctx.llm_calls, ctx.llm_retries, ctx.tool_calls
            req.tokens_in, req.tokens_out, req.tokens_estimated = ctx.tokens_in, ctx.tokens_out, ctx.tokens_estimated
            if cfg.llm.provider == "mock":
                req.cost_usd, req.cost_note = 0.0, "mock provider: no cost"
            else:
                req.cost_usd = round(ctx.cost_usd, 8)
                req.cost_note = (f"list price estimate {cfg.pricing.currency}, {cfg.pricing.source} "
                                 f"({cfg.pricing.retrieved})" + ("; tokens partly estimated" if ctx.tokens_estimated else "")
                                 + ("; an interrupted LLM call is not included: the provider reports no usage for it"
                                    if ctx.usage_unknown else ""))
            req.queue_ms, req.ttft_ms, req.duration_ms = queue_ms, ttft_ms, duration_ms
            req.trace_id = trace_id
            req.finished_at = func.now()
            await s.commit()


orchestrator = Orchestrator()
