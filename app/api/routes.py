from __future__ import annotations

import asyncio
import json
import time
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app import faults
from app.agent.orchestrator import Rejected, Replay, Started, orchestrator
from app.agent.state import Identity
from app.api.deps import current_identity, require_admin
from app.config import get_agent_config
from app.db.models import AgentRequest, LLMCallLog, ToolCallLog
from app.db.session import session_factory
from app.memory.conversations import ConversationNotFound, create_conversation, get_history, list_conversations
from app.memory.service import MemoryNotFound, MemoryService
from app.tickets import workflow

router = APIRouter(prefix="/v1")


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


class ConversationIn(BaseModel):
    title: str | None = Field(default=None, max_length=200)


@router.post("/conversations", status_code=201)
async def new_conversation(body: ConversationIn = Body(default_factory=ConversationIn),
                           ident: Identity = Depends(current_identity)):
    async with session_factory()() as s:
        conv = await create_conversation(s, ident.namespace, ident.user_id, ident.tenant_id, body.title)
    return {"id": str(conv.id), "title": conv.title}


@router.get("/conversations")
async def conversations(ident: Identity = Depends(current_identity)):
    async with session_factory()() as s:
        rows = await list_conversations(s, ident.namespace, ident.user_id)
    return [{"id": str(c.id), "title": c.title, "updated_at": c.updated_at.isoformat()} for c in rows]


@router.get("/conversations/{conversation_id}/messages")
async def messages(conversation_id: UUID, ident: Identity = Depends(current_identity)):
    try:
        async with session_factory()() as s:
            rows = await get_history(s, conversation_id, ident.namespace, ident.user_id, limit=200)
    except ConversationNotFound:
        raise HTTPException(404, "Conversation not found")
    return [{"seq": m.seq, "role": m.role, "content": m.content, "request_id": str(m.request_id) if m.request_id else None}
            for m in rows]


class MessageIn(BaseModel):
    text: str = Field(min_length=1)


@router.post("/conversations/{conversation_id}/messages")
async def post_message(conversation_id: UUID, body: MessageIn, request: Request,
                       ident: Identity = Depends(current_identity),
                       idempotency_key: str | None = Header(default=None)):
    received = time.monotonic()
    try:
        res = await orchestrator.start(ident, conversation_id, body.text, idempotency_key, received)
    except ConversationNotFound:
        raise HTTPException(404, "Conversation not found")
    if isinstance(res, Rejected):
        return JSONResponse(res.body, status_code=res.status)
    if isinstance(res, Replay):
        r = res.request

        async def replay():
            yield sse("meta", {"request_id": str(r.id), "conversation_id": str(r.conversation_id), "replay": True,
                               "config": r.config_name, "config_version": r.config_version, "trace_id": r.trace_id})
            yield sse("done", {"request_id": str(r.id), "status": r.status, "stop_reason": r.stop_reason,
                               "answer": r.answer_text, "sources": r.sources, "replay": True,
                               "config": r.config_name, "config_version": r.config_version})
        return StreamingResponse(replay(), media_type="text/event-stream")

    started: Started = res

    async def stream():
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(started.queue.get(), timeout=10)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield sse(event, data)
                if event == "done":
                    break
        finally:
            if not started.task.done():
                started.task.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Request-Id": str(started.request_id)})


def _request_view(r: AgentRequest) -> dict:
    return {
        "request_id": str(r.id), "conversation_id": str(r.conversation_id), "status": r.status,
        "stop_reason": r.stop_reason, "error": r.error, "attempt": r.attempt, "answer": r.answer_text,
        "answer_is_partial": r.answer_is_partial, "sources": r.sources, "config_name": r.config_name,
        "config_version": r.config_version, "prompt_version": r.prompt_version, "model": r.model,
        "index_version": r.index_version, "manifest": r.manifest, "llm_calls": r.llm_calls, "llm_retries": r.llm_retries,
        "tool_calls": r.tool_calls, "tokens_in": r.tokens_in, "tokens_out": r.tokens_out,
        "tokens_estimated": r.tokens_estimated, "cost_usd": r.cost_usd, "cost_note": r.cost_note,
        "queue_ms": r.queue_ms, "ttft_ms": r.ttft_ms, "duration_ms": r.duration_ms, "trace_id": r.trace_id,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
    }


@router.get("/requests/{request_id}")
async def get_request(request_id: UUID, ident: Identity = Depends(current_identity)):
    async with session_factory()() as s:
        r = await s.scalar(select(AgentRequest).where(AgentRequest.id == request_id,
                                                      AgentRequest.namespace == ident.namespace,
                                                      AgentRequest.user_id == ident.user_id))
    if r is None:
        raise HTTPException(404, "Request not found")
    return _request_view(r)


@router.post("/requests/{request_id}/cancel")
async def cancel_request(request_id: UUID, ident: Identity = Depends(current_identity)):
    res = await orchestrator.cancel(ident, request_id)
    return JSONResponse(res.body, status_code=res.status)


@router.get("/proposals")
async def proposals(conversation_id: UUID | None = None, ident: Identity = Depends(current_identity)):
    return await workflow.list_proposals(ident.namespace, ident.user_id, conversation_id)


@router.get("/proposals/{proposal_id}")
async def proposal(proposal_id: UUID, ident: Identity = Depends(current_identity)):
    p = await workflow.get_proposal(ident.namespace, ident.user_id, proposal_id)
    if p is None:
        raise HTTPException(404, "Proposal not found")
    return p


class ConfirmIn(BaseModel):
    content_hash: str = Field(min_length=64, max_length=64)


@router.post("/proposals/{proposal_id}/confirm")
async def confirm(proposal_id: UUID, body: ConfirmIn, ident: Identity = Depends(current_identity),
                  idempotency_key: str | None = Header(default=None)):
    if not idempotency_key:
        raise HTTPException(400, "Idempotency-Key header is required")
    cfg = get_agent_config()
    deadline = time.monotonic() + max(10.0, cfg.external.write_timeout_s * (cfg.external.max_retries + 1) + 5)
    res = await workflow.confirm(ident.namespace, ident.user_id, ident.token, proposal_id, body.content_hash,
                                 idempotency_key, deadline, tenant_id=ident.tenant_id)
    return JSONResponse(res.body, status_code=res.http_status)


@router.post("/proposals/{proposal_id}/cancel")
async def cancel_proposal(proposal_id: UUID, ident: Identity = Depends(current_identity)):
    res = await workflow.cancel(ident.namespace, ident.user_id, proposal_id)
    return JSONResponse(res.body, status_code=res.http_status)


class MemoryIn(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_]{1,64}$")
    value: str = Field(min_length=1, max_length=500)


class MemoryValue(BaseModel):
    value: str = Field(min_length=1, max_length=500)


@router.get("/memories")
async def list_memories(ident: Identity = Depends(current_identity)):
    return await MemoryService(get_agent_config()).list(ident.namespace, ident.user_id)


@router.post("/memories", status_code=201)
async def save_memory(body: MemoryIn, ident: Identity = Depends(current_identity)):
    return await MemoryService(get_agent_config()).save(ident.namespace, ident.user_id, body.key, body.value)


@router.put("/memories/{key}")
async def update_memory(key: str, body: MemoryValue, ident: Identity = Depends(current_identity)):
    try:
        return await MemoryService(get_agent_config()).update(ident.namespace, ident.user_id, key, body.value)
    except MemoryNotFound:
        raise HTTPException(404, "Memory not found")


@router.delete("/memories/{key}")
async def delete_memory(key: str, ident: Identity = Depends(current_identity)):
    try:
        return await MemoryService(get_agent_config()).delete(ident.namespace, ident.user_id, key)
    except MemoryNotFound:
        raise HTTPException(404, "Memory not found")


@router.get("/memories/search")
async def search_memory(q: str, ident: Identity = Depends(current_identity)):
    items, trace = await MemoryService(get_agent_config()).retrieve(ident.namespace, ident.user_id, q)
    return {"items": items, "trace": trace}


admin = APIRouter(prefix="/v1/admin", dependencies=[Depends(require_admin)])
test_admin = APIRouter(prefix="/v1/admin", dependencies=[Depends(require_admin)])


@admin.post("/memory/rebuild")
async def rebuild_memory():
    return await MemoryService(get_agent_config()).rebuild_index()


class FaultIn(BaseModel):
    namespace: str
    fault: str
    count: int = 1_000_000


@test_admin.post("/faults")
async def set_fault(body: FaultIn):
    from app.config import get_settings

    if not get_settings().test_mode or body.namespace == "default":
        raise HTTPException(400, "Faults are allowed only for test namespaces in test mode")
    try:
        faults.set_fault(body.namespace, body.fault, body.count)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return {"namespace": body.namespace, "faults": faults.snapshot(body.namespace)}


@test_admin.delete("/faults/{namespace}")
async def clear_faults(namespace: str):
    faults.clear(namespace)
    return {"namespace": namespace, "faults": {}}


@admin.get("/requests/{request_id}")
async def request_detail(request_id: UUID):
    async with session_factory()() as s:
        r = await s.get(AgentRequest, request_id)
        if r is None:
            raise HTTPException(404, "Request not found")
        tools = (await s.scalars(select(ToolCallLog).where(ToolCallLog.request_id == request_id)
                                 .order_by(ToolCallLog.seq))).all()
        llm = (await s.scalars(select(LLMCallLog).where(LLMCallLog.request_id == request_id)
                               .order_by(LLMCallLog.seq, LLMCallLog.attempt))).all()
    return {
        "request": {**_request_view(r), "namespace": r.namespace, "user_id": r.user_id, "input_text": r.input_text},
        "tool_calls": [{"seq": t.seq, "name": t.name, "initiator": t.initiator, "arguments": t.arguments,
                        "status": t.status, "error_code": t.error_code, "result": t.result,
                        "duration_ms": t.duration_ms} for t in tools],
        "llm_calls": [{"seq": c.seq, "attempt": c.attempt, "model": c.model, "prompt_version": c.prompt_version,
                       "params": c.params, "status": c.status, "error": c.error, "finish_reason": c.finish_reason,
                       "tokens_in": c.tokens_in, "tokens_out": c.tokens_out, "tokens_estimated": c.tokens_estimated,
                       "ttft_ms": c.ttft_ms, "duration_ms": c.duration_ms, "provider_queue_ms": c.provider_queue_ms,
                       "provider_total_ms": c.provider_total_ms, "cost_usd": c.cost_usd,
                       "context_snapshot": c.context_snapshot} for c in llm],
    }


@admin.get("/memories")
async def admin_memories(namespace: str, user_id: str):
    return await MemoryService(get_agent_config()).list(namespace, user_id, include_deleted=True)


@admin.get("/proposals")
async def admin_proposals(namespace: str):
    from app.db.models import TicketProposal

    async with session_factory()() as s:
        rows = (await s.scalars(select(TicketProposal).where(TicketProposal.namespace == namespace)
                                .order_by(TicketProposal.created_at))).all()
    return [{**workflow.proposal_view(p), "user_id": p.user_id} for p in rows]
