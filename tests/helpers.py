from __future__ import annotations

import json
from uuid import UUID, uuid4

import httpx

from external_service import contract
from tests.conftest import ADMIN, GRANT_SECRET, TOKENS, auth

TENANTS = {"alice": "aurora", "anton": "aurora", "olga": "aurora", "boris": "borealis"}


def sse_events(resp: httpx.Response) -> list[tuple[str, dict]]:
    events, event = [], None
    for line in resp.iter_lines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:") and event:
            events.append((event, json.loads(line[5:].strip())))
            event = None
    return events


def chat(app_url: str, user: str, ns: str, conv: str, text: str, key: str | None = None,
         timeout: float = 60) -> tuple[int, list[tuple[str, dict]], dict | None]:
    headers = auth(user, ns)
    if key:
        headers["Idempotency-Key"] = key
    with httpx.stream("POST", f"{app_url}/v1/conversations/{conv}/messages", json={"text": text},
                      headers=headers, timeout=timeout) as r:
        if r.status_code != 200:
            r.read()
            return r.status_code, [], r.json()
        return 200, sse_events(r), None


def new_conv(app_url: str, user: str, ns: str) -> str:
    r = httpx.post(f"{app_url}/v1/conversations", json={}, headers=auth(user, ns), timeout=10)
    r.raise_for_status()
    return r.json()["id"]


def app_fault(app_url: str, ns: str, fault: str, count: int = 1_000_000) -> None:
    httpx.post(f"{app_url}/v1/admin/faults", json={"namespace": ns, "fault": fault, "count": count},
               headers={"X-Admin-Token": ADMIN}, timeout=5).raise_for_status()


def ext_fault(ext_url: str, ns: str, fault: str, count: int = 1) -> None:
    httpx.post(f"{ext_url}/v1/admin/faults", json={"fault": fault, "count": count},
               headers={"X-Admin-Token": ADMIN, "X-Namespace": ns}, timeout=5).raise_for_status()


def ext_tickets(ext_url: str, ns: str) -> list[dict]:
    r = httpx.get(f"{ext_url}/v1/admin/state", headers={"X-Admin-Token": ADMIN, "X-Namespace": ns}, timeout=5)
    r.raise_for_status()
    return r.json()["tickets"]


def request_detail(app_url: str, request_id: str) -> dict:
    r = httpx.get(f"{app_url}/v1/admin/requests/{request_id}", headers={"X-Admin-Token": ADMIN}, timeout=5)
    r.raise_for_status()
    return r.json()


async def make_request_row(namespace: str, user: str, tenant: str, cfg) -> tuple[UUID, UUID]:
    from app.db.models import AgentRequest, Conversation
    from app.db.session import session_factory

    cid, rid = uuid4(), uuid4()
    async with session_factory()() as s:
        s.add(Conversation(id=cid, namespace=namespace, user_id=user, tenant_id=tenant))
        await s.flush()
        s.add(AgentRequest(id=rid, namespace=namespace, conversation_id=cid, user_id=user, tenant_id=tenant,
                           attempt=1, input_hash="x" * 64, input_text="test", status="completed",
                           config_name=cfg.name, config_version=cfg.config_version, prompt_version=cfg.prompt.version,
                           model=cfg.llm.model, answer_is_partial=False, llm_calls=0, llm_retries=0, tool_calls=0,
                           tokens_in=0, tokens_out=0, tokens_estimated=False))
        await s.commit()
    return cid, rid


def token(user: str) -> str:
    return TOKENS[user]


def grant_for(user: str, ns: str, body: dict, key: str, pid: str | None = None, *,
              secret: str = GRANT_SECRET, **overrides) -> str:
    kwargs = dict(namespace=ns, user_id=user, tenant_id=TENANTS[user], proposal_id=pid or key,
                  content_hash_=contract.content_hash(body), idempotency_key=key, ttl_s=120)
    kwargs.update(overrides)
    return contract.issue_grant(secret.encode(), **kwargs)


def ext_create(ext_url: str, user: str, ns: str, body: dict, key: str, grant: str | None,
               timeout: float = 10) -> httpx.Response:
    headers = {**auth(user, ns), "Idempotency-Key": key}
    if grant is not None:
        headers[contract.GRANT_HEADER] = grant
    return httpx.post(f"{ext_url}/v1/tickets", json=body, headers=headers, timeout=timeout)
