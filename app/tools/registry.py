from __future__ import annotations

import json
import re
import time
from typing import Any

from pydantic import ValidationError

from app import faults
from app.agent.state import BudgetExceeded, RequestContext
from app.db.models import ToolCallLog
from app.db.session import session_factory
from app.observability.tracing import set_attrs, span
from app.rag.search import KnowledgeUnavailable, search_knowledge
from app.services.external_api import ExternalError, get_external_client
from app.tools.schemas import (
    AccountResult,
    CreateTicketArgs,
    GetServiceStatusArgs,
    GetTicketArgs,
    ProposalResult,
    SaveMemoryArgs,
    SaveMemoryResult,
    SearchKnowledgeArgs,
    SearchKnowledgeResult,
    ServiceStatusResult,
    TicketResult,
    TOOL_SPECS,
)

REMEMBER_INTENT = re.compile(r"(запомни|запомнить|сохрани\w* в памят|remember)", re.IGNORECASE)


class ToolFailure(Exception):
    def __init__(self, code: str, message: str, status: str = "error"):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _canonical(name: str, args: Any) -> str:
    return name + ":" + json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)


async def _log(ctx: RequestContext, name: str, initiator: str, args: Any, status: str, code: str | None,
               result: Any, duration_ms: float) -> None:
    ctx.tool_seq += 1
    async with session_factory()() as s:
        s.add(ToolCallLog(request_id=ctx.request_id, seq=ctx.tool_seq, name=name, initiator=initiator,
                          arguments=args if isinstance(args, dict) else {"raw": str(args)[:500]},
                          status=status, error_code=code, result=result, duration_ms=duration_ms))
        await s.commit()


async def execute(ctx: RequestContext, name: str, raw_args: str | dict, initiator: str = "model") -> dict:
    budget = ctx.cfg.budget
    t0 = time.perf_counter()
    with span(f"tool.{name}", **{"tool.name": name, "tool.initiator": initiator}) as sp:
        if name not in TOOL_SPECS:
            env = {"ok": False, "error": {"code": "unknown_tool", "message": f"Tool '{name}' does not exist"}}
            await _log(ctx, name[:64], initiator, raw_args, "rejected", "unknown_tool", env, 0)
            set_attrs(sp, **{"tool.status": "rejected", "tool.error": "unknown_tool"})
            return env
        try:
            args_obj = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
            if not isinstance(args_obj, dict):
                raise ValueError("arguments must be a JSON object")
            args = TOOL_SPECS[name]["args"].model_validate(args_obj)
        except (ValueError, ValidationError) as exc:
            msg = exc.errors(include_url=False, include_input=False) if isinstance(exc, ValidationError) else str(exc)
            env = {"ok": False, "error": {"code": "invalid_arguments", "message": json.dumps(msg, ensure_ascii=False, default=str)[:400]}}
            await _log(ctx, name, initiator, raw_args if isinstance(raw_args, dict) else {"raw": str(raw_args)[:500]},
                       "rejected", "invalid_arguments", env, 0)
            set_attrs(sp, **{"tool.status": "rejected", "tool.error": "invalid_arguments"})
            return env

        key = _canonical(name, args.model_dump())
        if initiator == "model":
            if key in ctx.tool_cache:
                ctx.tool_repeats[key] = ctx.tool_repeats.get(key, 0) + 1
                if ctx.tool_repeats[key] > budget.max_identical_tool_calls:
                    await _log(ctx, name, initiator, args.model_dump(), "rejected", "repeated_call", None, 0)
                    raise BudgetExceeded("repeated_tool_call", f"Identical call to {name} repeated too many times")
                env = {**ctx.tool_cache[key], "note": "identical call already executed in this request; result reused"}
                await _log(ctx, name, initiator, args.model_dump(), "cached", None, {"reused": True}, 0)
                set_attrs(sp, **{"tool.status": "cached"})
                return env
            if ctx.tool_calls >= budget.max_tool_calls:
                await _log(ctx, name, initiator, args.model_dump(), "rejected", "tool_budget", None, 0)
                raise BudgetExceeded("max_tool_calls", f"Tool call budget ({budget.max_tool_calls}) exhausted")
            ctx.tool_calls += 1

        status, code = "ok", None
        try:
            data, trace_extra = await _run(ctx, name, args)
            env = {"ok": True, "data": data}
            log_result = {"data": data, **trace_extra}
        except ToolFailure as exc:
            status, code = exc.status, exc.code
            env = {"ok": False, "error": {"code": exc.code, "message": exc.message}}
            log_result = env
        dur = (time.perf_counter() - t0) * 1000
        if initiator == "model" and status == "ok":
            ctx.tool_cache[key] = env
        await _log(ctx, name, initiator, args.model_dump(), status, code, log_result, dur)
        set_attrs(sp, **{"tool.status": status, "tool.error": code, "tool.arguments": args.model_dump(),
                         "tool.duration_ms": round(dur, 2), "tool.result": log_result})
        return env


async def _run(ctx: RequestContext, name: str, args) -> tuple[Any, dict]:
    ident = ctx.identity
    client = get_external_client()
    deadline = ctx.deadline

    if name == "search_knowledge":
        a: SearchKnowledgeArgs = args
        try:
            if faults.active(ident.namespace, "vector_store_down"):
                raise KnowledgeUnavailable("injected vector_store_down")
            out = await search_knowledge(a.query, ident, ctx.cfg)
        except KnowledgeUnavailable as exc:
            raise ToolFailure("knowledge_unavailable", "Documentation search is temporarily unavailable") from exc
        for c in out.candidates:
            if c["document_id"] not in ctx.retrieved_docs:
                ctx.retrieved_docs.append(c["document_id"])
        res = SearchKnowledgeResult(index_version=out.index_version or "unknown", hits=out.hits,
                                    note=None if out.hits else "no sufficiently relevant current documents")
        return res.model_dump(), {"retrieval": out.trace_view(), "duration_ms": round(out.duration_ms, 2)}

    try:
        if name == "get_account":
            acc = await client.get("/v1/account", ident.token, ident.namespace, deadline=deadline)
            if acc.get("tenant_id") != ident.tenant_id:
                raise ToolFailure("forbidden", "Account does not belong to the caller", "rejected")
            ctx.account = acc
            return AccountResult.model_validate(acc).model_dump(), {}

        if name == "get_service_status":
            a: GetServiceStatusArgs = args
            if ctx.account is None:
                ctx.account = await client.get("/v1/account", ident.token, ident.namespace, deadline=deadline)
            if a.region != ctx.account["region"]:
                raise ToolFailure("region_mismatch",
                                  f"The organization's region is '{ctx.account['region']}'; status was not requested "
                                  f"for region '{a.region}'", "rejected")
            st = await client.get(f"/v1/services/{a.service_id}/status", ident.token, ident.namespace,
                                  params={"region": a.region}, deadline=deadline)
            return ServiceStatusResult.model_validate(st).model_dump(), {}

        if name == "get_ticket":
            a: GetTicketArgs = args
            try:
                t = await client.get(f"/v1/tickets/{a.ticket_id}", ident.token, ident.namespace, deadline=deadline)
            except ExternalError as exc:
                if exc.code == "not_found":
                    raise ToolFailure("not_found_or_forbidden",
                                      "No ticket with this id is visible to the current user") from exc
                raise
            visible = t.get("tenant_id") == ident.tenant_id and (ident.role == "operator" or t.get("user_id") == ident.user_id)
            if not visible:
                raise ToolFailure("not_found_or_forbidden", "No ticket with this id is visible to the current user")
            return TicketResult.model_validate({k: t[k] for k in TicketResult.model_fields}).model_dump(), {}
    except ExternalError as exc:
        raise ToolFailure(f"upstream_{exc.code}", f"Domain service error: {exc.message[:160]}") from exc

    if name == "create_ticket":
        from app.tickets.workflow import propose

        a: CreateTicketArgs = args
        p = await propose(ident.namespace, ctx.conversation_id, ident.user_id, ctx.request_id, a)
        ctx.proposals.append(p["proposal_id"])
        await ctx.emit("proposal", {"proposal_id": p["proposal_id"], "content_hash": p["content_hash"],
                                    "payload": p["payload"], "superseded": p["superseded"],
                                    "confirm": f"POST /v1/proposals/{p['proposal_id']}/confirm"})
        return ProposalResult.model_validate(p).model_dump(), {}

    if name == "save_memory":
        a: SaveMemoryArgs = args
        if not REMEMBER_INTENT.search(ctx.user_text):
            raise ToolFailure("not_requested_by_user",
                              "Memory can only be saved when the user explicitly asks to remember something", "rejected")
        from app.memory.service import MemoryService

        m = await MemoryService(ctx.cfg).save(ident.namespace, ident.user_id, a.key, a.value, source="agent")
        return SaveMemoryResult(key=m["key"], version=m["version"]).model_dump(), {}

    raise ToolFailure("unknown_tool", name, "rejected")
