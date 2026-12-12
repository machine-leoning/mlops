from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import select, update

from app.config import get_settings
from app.db.models import ConfirmationKey, Conversation, TicketProposal
from app.db.session import session_factory
from app.services.external_api import ExternalError, get_external_client
from app.tools.schemas import CreateTicketArgs
from external_service import contract


def content_hash(payload: dict) -> str:
    return contract.content_hash(payload)


def _grant_secret() -> bytes | None:
    raw = get_settings().ticket_grant_secret
    return contract.load_secret(raw.get_secret_value() if raw is not None else None)


def proposal_view(p: TicketProposal) -> dict:
    return {
        "proposal_id": str(p.id), "status": p.status, "content_hash": p.content_hash, "payload": p.payload,
        "conversation_id": str(p.conversation_id), "superseded_by": str(p.superseded_by) if p.superseded_by else None,
        "ticket_id": p.ticket_id, "ticket": p.ticket, "attempts": p.attempts, "error": p.error,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


async def propose(namespace: str, conversation_id: UUID, user_id: str, request_id: UUID | None,
                  args: CreateTicketArgs) -> dict:
    payload = args.model_dump()
    h = content_hash(payload)
    pid = uuid4()
    async with session_factory()() as s:
        old = (await s.scalars(select(TicketProposal.id).where(
            TicketProposal.namespace == namespace, TicketProposal.conversation_id == conversation_id,
            TicketProposal.user_id == user_id, TicketProposal.status == "pending"))).all()
        if old:
            await s.execute(update(TicketProposal).where(TicketProposal.id.in_(old))
                            .values(status="superseded", superseded_by=pid))
        s.add(TicketProposal(
            id=pid, namespace=namespace, conversation_id=conversation_id, user_id=user_id, request_id=request_id,
            payload=payload, content_hash=h, status="pending", external_idempotency_key=f"proposal-{pid}",
            attempts=0,
        ))
        await s.commit()
    return {"proposal_id": str(pid), "content_hash": h, "status": "pending", "payload": payload,
            "superseded": [str(o) for o in old]}


@dataclass
class ConfirmResult:
    http_status: int
    body: dict


async def get_proposal(namespace: str, user_id: str, proposal_id: UUID) -> dict | None:
    async with session_factory()() as s:
        p = await s.scalar(select(TicketProposal).where(
            TicketProposal.id == proposal_id, TicketProposal.namespace == namespace, TicketProposal.user_id == user_id))
        return proposal_view(p) if p else None


async def list_proposals(namespace: str, user_id: str, conversation_id: UUID | None = None) -> list[dict]:
    async with session_factory()() as s:
        q = select(TicketProposal).where(TicketProposal.namespace == namespace, TicketProposal.user_id == user_id)
        if conversation_id:
            q = q.where(TicketProposal.conversation_id == conversation_id)
        rows = (await s.scalars(q.order_by(TicketProposal.created_at.desc()))).all()
        return [proposal_view(p) for p in rows]


async def confirm(namespace: str, user_id: str, token: str, proposal_id: UUID, expected_hash: str,
                  confirmation_key: str, deadline: float | None = None,
                  tenant_id: str | None = None) -> ConfirmResult:
    if not confirmation_key or len(confirmation_key) > 200:
        return ConfirmResult(400, {"error": "invalid_idempotency_key"})
    secret = _grant_secret()
    if secret is None:
        return ConfirmResult(503, {"error": "ticket_creation_disabled",
                                   "message": "Ticket creation is not configured"})
    async with session_factory()() as s:
        p = await s.scalar(select(TicketProposal).where(
            TicketProposal.id == proposal_id, TicketProposal.namespace == namespace,
            TicketProposal.user_id == user_id).with_for_update())
        if p is None:
            return ConfirmResult(404, {"error": "proposal_not_found"})
        ck = await s.scalar(select(ConfirmationKey).where(
            ConfirmationKey.namespace == namespace, ConfirmationKey.user_id == user_id,
            ConfirmationKey.key == confirmation_key))
        if ck is not None and (ck.proposal_id != p.id or ck.content_hash != expected_hash):
            return ConfirmResult(409, {"error": "idempotency_key_reused",
                                       "message": "This key was already used for a different confirmation"})
        if p.content_hash != expected_hash:
            return ConfirmResult(409, {"error": "content_mismatch",
                                       "message": "Proposal content differs from what was confirmed; review it again",
                                       "proposal": proposal_view(p)})
        if p.status == "completed":
            return ConfirmResult(200, {"status": "completed", "replay": True, "ticket_id": p.ticket_id,
                                       "ticket": p.ticket, "proposal_id": str(p.id)})
        if p.status == "superseded":
            return ConfirmResult(409, {"error": "proposal_superseded", "superseded_by": str(p.superseded_by),
                                       "message": "The proposal was changed; confirm the new proposal"})
        if p.status in {"cancelled", "failed"}:
            return ConfirmResult(409, {"error": f"proposal_{p.status}"})
        try:
            intact = content_hash(p.payload) == p.content_hash
        except ValueError:
            intact = False
        if not intact:
            return ConfirmResult(409, {"error": "proposal_integrity_error",
                                       "message": "Stored proposal content does not match its hash"})
        conv_tenant = await s.scalar(select(Conversation.tenant_id).where(Conversation.id == p.conversation_id))
        if tenant_id and conv_tenant and tenant_id != conv_tenant:
            return ConfirmResult(403, {"error": "tenant_mismatch"})
        tenant = tenant_id or conv_tenant
        if not tenant:
            return ConfirmResult(409, {"error": "tenant_unknown"})
        if ck is None:
            s.add(ConfirmationKey(namespace=namespace, user_id=user_id, key=confirmation_key,
                                  proposal_id=p.id, content_hash=expected_hash))
        p.status = "confirming"
        p.confirmation_key = p.confirmation_key or confirmation_key
        p.attempts += 1
        payload, ext_key, chash = dict(p.payload), p.external_idempotency_key, p.content_hash
        await s.commit()

    grant = contract.issue_grant(secret, namespace=namespace, user_id=user_id, tenant_id=tenant,
                                 proposal_id=str(proposal_id), content_hash_=chash, idempotency_key=ext_key,
                                 ttl_s=get_settings().ticket_grant_ttl_s)
    try:
        ticket, attempts = await get_external_client().create_ticket(token, namespace, payload, ext_key, deadline,
                                                                     grant=grant)
    except ExternalError as exc:
        async with session_factory()() as s:
            p = await s.get(TicketProposal, proposal_id, with_for_update=True)
            retryable = exc.retryable or exc.outcome_unknown
            if p.status != "completed":
                p.status = "failed_retryable" if retryable else "failed"
                p.error = str(exc)
            await s.commit()
        if retryable:
            return ConfirmResult(503, {"status": "outcome_unknown" if exc.outcome_unknown else "retryable_error",
                                       "error": exc.code, "proposal_id": str(proposal_id),
                                       "message": "Retry the confirmation with the same Idempotency-Key; "
                                                  "a duplicate ticket cannot be created."})
        return ConfirmResult(502, {"status": "failed", "error": exc.code, "message": exc.message})

    async with session_factory()() as s:
        p = await s.get(TicketProposal, proposal_id, with_for_update=True)
        p.status = "completed"
        p.ticket_id = ticket["ticket_id"]
        p.ticket = ticket
        p.error = None
        await s.commit()
    return ConfirmResult(200, {"status": "completed", "replay": False, "ticket_id": ticket["ticket_id"],
                               "ticket": ticket, "proposal_id": str(proposal_id),
                               "upstream_attempts": attempts,
                               "upstream_idempotent_replay": bool(ticket.get("idempotent_replay"))})


async def cancel(namespace: str, user_id: str, proposal_id: UUID) -> ConfirmResult:
    async with session_factory()() as s:
        p = await s.scalar(select(TicketProposal).where(
            TicketProposal.id == proposal_id, TicketProposal.namespace == namespace,
            TicketProposal.user_id == user_id).with_for_update())
        if p is None:
            return ConfirmResult(404, {"error": "proposal_not_found"})
        if p.status != "pending":
            return ConfirmResult(409, {"error": f"cannot_cancel_{p.status}"})
        p.status = "cancelled"
        await s.commit()
        return ConfirmResult(200, proposal_view(p))
