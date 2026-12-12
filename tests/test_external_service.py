import asyncio
import time

import httpx

from external_service import contract
from tests.conftest import ADMIN, GRANT_SECRET, TOKENS, auth
from tests.helpers import ext_create, ext_fault, ext_tickets, grant_for

BODY = {"service_id": "upload", "subject": "Медленно", "description": "Загрузка медленная", "priority": "P2"}
OTHER_BODY = {**BODY, "priority": "P1"}


def test_auth_required_and_tenant_from_token(stand, ns):
    url = stand["external"].url
    assert httpx.get(f"{url}/v1/account").status_code == 401
    assert httpx.get(f"{url}/v1/account", headers={"Authorization": "Bearer wrong"}).status_code == 401
    acc = httpx.get(f"{url}/v1/account", headers=auth("alice", ns)).json()
    assert acc["tenant_id"] == "aurora" and acc["plan"] == "Team"
    assert httpx.get(f"{url}/v1/account", headers=auth("boris", ns)).json()["plan"] == "Business"


def test_ticket_visibility_rules(stand, ns):
    url = stand["external"].url
    get = lambda user, tid: httpx.get(f"{url}/v1/tickets/{tid}", headers=auth(user, ns)).status_code
    assert get("alice", "T100") == 200
    assert get("alice", "T101") == 404
    assert get("olga", "T101") == 200
    assert get("olga", "T200") == 404
    assert get("alice", "T200") == 404
    assert get("boris", "T200") == 200


def test_service_id_validated(stand, ns):
    url = stand["external"].url
    r = httpx.get(f"{url}/v1/services/rm-rf/status", params={"region": "eu"}, headers=auth("alice", ns))
    assert r.status_code == 422


def _status(url, user, ns, service_id, region):
    return httpx.get(f"{url}/v1/services/{service_id}/status", params={"region": region}, headers=auth(user, ns))


def test_service_status_foreign_region_forbidden(stand, ns):
    url = stand["external"].url
    r = _status(url, "alice", ns, "auth", "us")
    assert r.status_code == 403
    assert "status" not in r.json()


def test_service_status_own_region_allowed(stand, ns):
    url = stand["external"].url
    r = _status(url, "boris", ns, "auth", "us")
    assert r.status_code == 200
    assert r.json()["service_id"] == "auth" and r.json()["region"] == "us"
    assert _status(url, "boris", ns, "auth", "eu").status_code == 403


def test_idempotent_create(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    g = grant_for("alice", ns, BODY, "k1")
    assert httpx.post(f"{url}/v1/tickets", json=BODY).status_code == 401
    no_key = httpx.post(f"{url}/v1/tickets", json=BODY, headers={**auth("alice", ns), contract.GRANT_HEADER: g})
    assert no_key.status_code == 400
    r1 = ext_create(url, "alice", ns, BODY, "k1", g)
    r2 = ext_create(url, "alice", ns, BODY, "k1", g)
    assert r1.status_code == 201 and r2.status_code == 200
    assert r1.json()["ticket_id"] == r2.json()["ticket_id"] and r2.json()["idempotent_replay"]
    assert r1.json()["tenant_id"] == "aurora" and r1.json()["user_id"] == "alice"
    assert ext_create(url, "alice", ns, OTHER_BODY, "k1", g).status_code == 403
    r3 = ext_create(url, "alice", ns, OTHER_BODY, "k1", grant_for("alice", ns, OTHER_BODY, "k1"))
    assert r3.status_code == 409
    r4 = ext_create(url, "alice", ns, {**BODY, "tenant_id": "borealis"}, "k2", grant_for("alice", ns, BODY, "k2"))
    assert r4.status_code == 422
    assert len(ext_tickets(url, ns)) == before + 1


def test_lost_response_then_retry_returns_same_ticket(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    ext_fault(url, ns, "lost_write_response", 1)
    g = grant_for("alice", ns, BODY, "lost-1")
    try:
        ext_create(url, "alice", ns, BODY, "lost-1", g, timeout=1.0)
        raise AssertionError("expected timeout")
    except httpx.TimeoutException:
        pass
    r = ext_create(url, "alice", ns, BODY, "lost-1", g, timeout=5)
    assert r.status_code == 200 and r.json()["idempotent_replay"]
    assert len(ext_tickets(url, ns)) == before + 1


def test_seed_is_idempotent_and_keeps_runtime_tickets(stand, ns):
    url = stand["external"].url
    tid = ext_create(url, "alice", ns, BODY, "seed-k", grant_for("alice", ns, BODY, "seed-k")).json()["ticket_id"]
    for _ in range(2):
        r = httpx.post(f"{url}/v1/admin/seed", headers={"X-Admin-Token": ADMIN, "X-Namespace": ns})
        assert r.status_code == 200 and r.json()["tickets_added"] == 0
    ids = [t["ticket_id"] for t in ext_tickets(url, ns)]
    assert tid in ids and len(ids) == len(set(ids))


def test_namespaces_are_isolated(stand, ns):
    url = stand["external"].url
    tid = ext_create(url, "alice", ns, BODY, "iso", grant_for("alice", ns, BODY, "iso")).json()["ticket_id"]
    other = ns + "-other"
    assert httpx.get(f"{url}/v1/tickets/{tid}", headers=auth("alice", other)).status_code == 404


def test_admin_requires_token(stand, ns):
    url = stand["external"].url
    assert httpx.post(f"{url}/v1/admin/seed").status_code == 403
    assert httpx.post(f"{url}/v1/admin/faults", json={"fault": "write_error_500"},
                      headers={"X-Admin-Token": "nope"}).status_code == 403


def _reason(r: httpx.Response) -> str:
    return r.json()["detail"].removeprefix("Confirmation grant rejected: ")


def test_direct_create_without_valid_grant_is_rejected(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    key = "direct-1"
    good = grant_for("alice", ns, BODY, key)
    other_claims = grant_for("alice", ns, OTHER_BODY, key).split(".")[1]
    now = time.time()
    cases = {
        "missing_grant": None,
        "malformed_grant": "garbage",
        "bad_signature": [
            "v1.e30.AAAA",
            grant_for("alice", ns, BODY, key, secret="x" * 48),
            ".".join([good.split(".")[0], other_claims, good.split(".")[2]]),
        ],
        "expired": grant_for("alice", ns, BODY, key, now=now - 1000),
        "issued_in_future": grant_for("alice", ns, BODY, key, now=now + 600),
        "ttl_too_long": grant_for("alice", ns, BODY, key, ttl_s=3600),
        "wrong_issuer": grant_for("alice", ns, BODY, key, issuer="someone-else"),
        "wrong_audience": grant_for("alice", ns, BODY, key, audience="another-service"),
        "wrong_action": grant_for("alice", ns, BODY, key, action="ticket.close"),
        "proposal_not_confirmed": grant_for("alice", ns, BODY, key, proposal_status="pending"),
        "namespace_mismatch": grant_for("alice", ns + "-x", BODY, key),
        "idempotency_key_mismatch": grant_for("alice", ns, BODY, "another-key"),
    }
    for reason, grants in cases.items():
        for g in grants if isinstance(grants, list) else [grants]:
            r = ext_create(url, "alice", ns, BODY, key, g)
            assert r.status_code == 403, (reason, r.text)
            assert _reason(r) == reason
            assert GRANT_SECRET not in r.text
    assert len(ext_tickets(url, ns)) == before


def test_grant_bound_to_user_and_tenant(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    alice_grant = grant_for("alice", ns, BODY, "bind-1")
    assert _reason(ext_create(url, "anton", ns, BODY, "bind-1", alice_grant)) == "user_mismatch"
    assert _reason(ext_create(url, "boris", ns, BODY, "bind-1", alice_grant)) == "user_mismatch"
    forged = grant_for("boris", ns, BODY, "bind-2", tenant_id="aurora")
    assert _reason(ext_create(url, "boris", ns, BODY, "bind-2", forged)) == "tenant_mismatch"
    forged = grant_for("alice", ns, BODY, "bind-3", tenant_id="borealis")
    assert _reason(ext_create(url, "alice", ns, BODY, "bind-3", forged)) == "tenant_mismatch"
    for extra in ({"tenant_id": "borealis"}, {"user_id": "boris"}):
        r = ext_create(url, "alice", ns, {**BODY, **extra}, "bind-4", grant_for("alice", ns, BODY, "bind-4"))
        assert r.status_code == 422
    assert len(ext_tickets(url, ns)) == before


def test_content_substitution_rejected(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    g = grant_for("alice", ns, BODY, "subst-1")
    for body in (OTHER_BODY, {**BODY, "description": BODY["description"] + " "}, {**BODY, "service_id": "auth"}):
        r = ext_create(url, "alice", ns, body, "subst-1", g)
        assert r.status_code == 403 and _reason(r) == "content_mismatch"
    assert len(ext_tickets(url, ns)) == before


def test_proposal_id_is_single_use(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    pid, key = "p-single", "proposal-p-single"
    r1 = ext_create(url, "alice", ns, BODY, key, grant_for("alice", ns, BODY, key, pid))
    assert r1.status_code == 201
    r = ext_create(url, "alice", ns, BODY, key + "-b", grant_for("alice", ns, BODY, key + "-b", pid))
    assert r.status_code == 409
    assert ext_create(url, "alice", ns, OTHER_BODY, key, grant_for("alice", ns, OTHER_BODY, key, pid)).status_code == 409
    r = ext_create(url, "alice", ns, OTHER_BODY, key + "-c", grant_for("alice", ns, OTHER_BODY, key + "-c", pid))
    assert r.status_code == 409
    assert ext_create(url, "anton", ns, BODY, key, grant_for("anton", ns, BODY, key, pid)).status_code == 409
    r2 = ext_create(url, "alice", ns, BODY, key, grant_for("alice", ns, BODY, key, pid))
    assert r2.status_code == 200 and r2.json()["idempotent_replay"]
    assert r2.json()["ticket_id"] == r1.json()["ticket_id"]
    assert len(ext_tickets(url, ns)) == before + 1


async def _parallel(url: str, ns: str, reqs: list[tuple[str, dict, str, str]]) -> list[httpx.Response]:
    async with httpx.AsyncClient(timeout=15) as c:
        async def one(user, body, key, grant):
            return await c.post(f"{url}/v1/tickets", json=body,
                                headers={**auth(user, ns), "Idempotency-Key": key, contract.GRANT_HEADER: grant})
        return await asyncio.gather(*[one(*r) for r in reqs])


async def test_parallel_requests_with_one_grant(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    g = grant_for("alice", ns, BODY, "par-1")
    rs = await _parallel(url, ns, [("alice", BODY, "par-1", g)] * 6)
    codes = sorted(r.status_code for r in rs)
    assert codes == [200] * 5 + [201]
    assert len({r.json()["ticket_id"] for r in rs}) == 1
    assert len(ext_tickets(url, ns)) == before + 1


async def test_parallel_different_keys_for_one_proposal(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    pid = "p-par"
    rs = await _parallel(url, ns, [("alice", BODY, k, grant_for("alice", ns, BODY, k, pid)) for k in ("par-a", "par-b")])
    assert sorted(r.status_code for r in rs) == [201, 409]
    assert len(ext_tickets(url, ns)) == before + 1


async def test_parallel_changed_content_for_one_proposal(stand, ns):
    url = stand["external"].url
    before = len(ext_tickets(url, ns))
    pid, key = "p-chg", "proposal-p-chg"
    rs = await _parallel(url, ns, [("alice", b, key, grant_for("alice", ns, b, key, pid)) for b in (BODY, OTHER_BODY)])
    assert sorted(r.status_code for r in rs) == [201, 409]
    created = next(r for r in rs if r.status_code == 201).json()
    assert len(ext_tickets(url, ns)) == before + 1
    winner = BODY if created["priority"] == BODY["priority"] else OTHER_BODY
    assert {k: created[k] for k in BODY} == winner


def test_admin_fixture_tickets_test_mode_only(stand, ns):
    url = stand["external"].url
    path = f"{url}/v1/admin/tickets"
    payload = {"user_id": "alice", "ticket": BODY}
    assert httpx.post(path, json=payload, headers={"X-Namespace": ns}).status_code == 403
    assert httpx.post(path, json=payload, headers={"X-Admin-Token": "nope", "X-Namespace": ns}).status_code == 403
    assert httpx.post(path, json=payload, headers={**auth("alice", ns), "X-Admin-Token": TOKENS["alice"]}).status_code == 403
    admin = {"X-Admin-Token": ADMIN}
    assert httpx.post(path, json=payload, headers=admin).status_code == 400
    assert httpx.post(path, json=payload, headers={**admin, "X-Namespace": "default"}).status_code == 400
    assert httpx.post(path, json={"user_id": "mallory", "ticket": BODY},
                      headers={**admin, "X-Namespace": ns}).status_code == 422
    assert httpx.post(path, json={**payload, "tenant_id": "borealis"},
                      headers={**admin, "X-Namespace": ns}).status_code == 422
    r = httpx.post(path, json=payload, headers={**admin, "X-Namespace": ns})
    assert r.status_code == 201 and r.json()["tenant_id"] == "aurora" and r.json()["user_id"] == "alice"
    tid = r.json()["ticket_id"]
    assert httpx.get(f"{url}/v1/tickets/{tid}", headers=auth("alice", ns)).status_code == 200
    assert httpx.get(f"{url}/v1/tickets/{tid}", headers=auth("alice", ns + "-other")).status_code == 404
    assert tid not in {t["ticket_id"] for t in ext_tickets(url, ns + "-other")}
