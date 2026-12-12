import asyncio
import time
from uuid import UUID

from sqlalchemy import update

from app.config import get_agent_config
from app.db.models import TicketProposal
from app.db.session import session_factory
from app.tickets import workflow
from app.tools.schemas import CreateTicketArgs
from tests.helpers import ext_fault, ext_tickets, make_request_row, token

ARGS = CreateTicketArgs(service_id="search", subject="Поиск не находит файл",
                        description="Поиск не находит мой файл, помогите проверить.", priority="P3")


async def _proposal(ns, args=ARGS):
    cid, rid = await make_request_row(ns, "alice", "aurora", get_agent_config())
    return cid, await workflow.propose(ns, cid, "alice", rid, args)


def _new(ext, ns, before):
    return [t for t in ext_tickets(ext, ns) if t["ticket_id"] not in before]


async def test_confirm_creates_exactly_one_and_replays(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    r1 = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "create-1")
    assert r1.http_status == 200 and r1.body["status"] == "completed" and not r1.body["replay"]
    r2 = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "create-1")
    assert r2.http_status == 200 and r2.body["replay"] and r2.body["ticket_id"] == r1.body["ticket_id"]
    new = _new(ext, ns, before)
    assert len(new) == 1 and new[0]["ticket_id"] == r1.body["ticket_id"]
    assert new[0]["user_id"] == "alice" and new[0]["tenant_id"] == "aurora"


async def test_wrong_user_hash_or_reused_key_rejected(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    assert (await workflow.confirm(ns, "anton", token("anton"), pid, p["content_hash"], "k")).http_status == 404
    assert (await workflow.confirm(ns, "alice", token("alice"), pid, "0" * 64, "k")).http_status == 409
    ok = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "k-a")
    assert ok.http_status == 200
    _, p2 = await _proposal(ns)
    r = await workflow.confirm(ns, "alice", token("alice"), UUID(p2["proposal_id"]), p2["content_hash"], "k-a")
    assert r.http_status == 409 and r.body["error"] == "idempotency_key_reused"
    assert len(_new(ext, ns, before)) == 1


async def test_changed_proposal_supersedes_old_one(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    cid, p1 = await _proposal(ns)
    changed = ARGS.model_copy(update={"description": "Проблема только с файлом report.csv"})
    p2 = await workflow.propose(ns, cid, "alice", None, changed)
    assert p2["superseded"] == [p1["proposal_id"]] and p2["content_hash"] != p1["content_hash"]
    r = await workflow.confirm(ns, "alice", token("alice"), UUID(p1["proposal_id"]), p1["content_hash"], "create-3")
    assert r.http_status == 409 and r.body["error"] == "proposal_superseded"
    assert _new(ext, ns, before) == []


async def test_lost_response_retried_with_same_key(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    ext_fault(ext, ns, "lost_write_response", 1)
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    r = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "create-2")
    assert r.http_status == 200 and r.body["upstream_attempts"] == 2 and r.body["upstream_idempotent_replay"]
    r2 = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "create-2")
    assert r2.body["ticket_id"] == r.body["ticket_id"]
    assert len(_new(ext, ns, before)) == 1


async def test_exhausted_retries_then_manual_retry(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    ext_fault(ext, ns, "write_error_500", 10)
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    r = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "retry-k")
    assert r.http_status == 503 and r.body["status"] == "retryable_error"
    assert (await workflow.get_proposal(ns, "alice", pid))["status"] == "failed_retryable"
    ext_fault(ext, ns, "write_error_500", 0)
    r2 = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "retry-k")
    assert r2.http_status == 200
    assert len(_new(ext, ns, before)) == 1


async def test_concurrent_confirmations_create_one_ticket(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    results = await asyncio.gather(*[
        workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "same-key") for _ in range(5)])
    ids = {r.body.get("ticket_id") for r in results if r.http_status == 200}
    assert len(ids) == 1
    assert len(_new(ext, ns, before)) == 1


async def test_repeat_confirmation_after_lost_response(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    ext_fault(ext, ns, "lost_write_response", 1)
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    r1 = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "lost-k",
                                deadline=time.monotonic() + 1.5)
    assert r1.http_status == 503 and r1.body["status"] == "outcome_unknown"
    assert (await workflow.get_proposal(ns, "alice", pid))["status"] == "failed_retryable"
    assert len(_new(ext, ns, before)) == 1
    r2 = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "lost-k")
    assert r2.http_status == 200 and r2.body["upstream_idempotent_replay"]
    new = _new(ext, ns, before)
    assert len(new) == 1 and new[0]["ticket_id"] == r2.body["ticket_id"]


async def test_parallel_confirmations_with_different_keys_create_one_ticket(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    results = await asyncio.gather(*[
        workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], f"key-{i}") for i in range(3)])
    assert {r.http_status for r in results} == {200}
    assert len({r.body["ticket_id"] for r in results}) == 1
    assert len(_new(ext, ns, before)) == 1


async def test_tampered_stored_payload_is_not_sent(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    pid = UUID(p["proposal_id"])
    async with session_factory()() as s:
        await s.execute(update(TicketProposal).where(TicketProposal.id == pid)
                        .values(payload={**p["payload"], "priority": "P1"}))
        await s.commit()
    r = await workflow.confirm(ns, "alice", token("alice"), pid, p["content_hash"], "tamper-k")
    assert r.http_status == 409 and r.body["error"] == "proposal_integrity_error"
    assert (await workflow.get_proposal(ns, "alice", pid))["status"] == "pending"
    assert _new(ext, ns, before) == []


async def test_confirm_fails_closed_without_secret(stand, ns, monkeypatch):
    from app.config import get_settings

    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    for value in ("", "too-short"):
        monkeypatch.setenv("TICKET_GRANT_SECRET", value)
        get_settings.cache_clear()
        r = await workflow.confirm(ns, "alice", token("alice"), UUID(p["proposal_id"]), p["content_hash"], "ns-k")
        assert r.http_status == 503 and r.body["error"] == "ticket_creation_disabled"
    get_settings.cache_clear()
    assert (await workflow.get_proposal(ns, "alice", UUID(p["proposal_id"])))["status"] == "pending"
    assert _new(ext, ns, before) == []


async def test_confirm_refuses_foreign_tenant(stand, ns):
    ext = stand["external"].url
    before = {t["ticket_id"] for t in ext_tickets(ext, ns)}
    _, p = await _proposal(ns)
    r = await workflow.confirm(ns, "alice", token("alice"), UUID(p["proposal_id"]), p["content_hash"], "ten-k",
                               tenant_id="borealis")
    assert r.http_status == 403 and r.body["error"] == "tenant_mismatch"
    assert _new(ext, ns, before) == []
