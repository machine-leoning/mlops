from __future__ import annotations

import hashlib
import json
import os
import secrets
import time

import pytest
from fastapi.testclient import TestClient

from app.config import ROOT, Settings
from app.tickets import workflow
from app.tools.schemas import CreateTicketArgs
from external_service import contract

_prev = os.environ.get("EXTERNAL_NO_AUTOAPP")
os.environ["EXTERNAL_NO_AUTOAPP"] = "1"
try:
    from external_service.main import TicketIn, create_app
finally:
    if _prev is None:
        os.environ.pop("EXTERNAL_NO_AUTOAPP", None)
    else:
        os.environ["EXTERNAL_NO_AUTOAPP"] = _prev

SAMPLES = [
    {"service_id": "upload", "subject": "Медленно", "description": "Загрузка медленная", "priority": "P2"},
    {"priority": "P3", "description": "Кавычки \" и \\ слэш,\nперевод строки\tи таб 🚀", "subject": "ёЁ — «»",
     "service_id": "search"},
    {"service_id": "auth", "subject": "abc", "description": "  spaces  kept  ", "priority": "P1"},
]
SECRET = secrets.token_urlsafe(48).encode()


def _legacy_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@pytest.mark.parametrize("payload", SAMPLES)
def test_same_hash_in_app_and_domain_service(payload):
    app_side = workflow.content_hash(CreateTicketArgs(**payload).model_dump())
    domain_side = contract.content_hash(TicketIn(**payload).model_dump())
    assert app_side == domain_side == contract.content_hash(payload) == _legacy_hash(payload)


def test_key_order_does_not_matter_but_every_value_does():
    a = SAMPLES[0]
    assert contract.content_hash(dict(reversed(list(a.items())))) == contract.content_hash(a)
    seen = {contract.content_hash(a)}
    for k, v in (("priority", "P1"), ("subject", "Медленно "), ("description", "загрузка медленная"),
                 ("service_id", "auth")):
        seen.add(contract.content_hash({**a, k: v}))
    assert len(seen) == 5


def test_app_and_domain_schemas_have_the_same_fields():
    assert set(CreateTicketArgs.model_fields) == set(TicketIn.model_fields) == set(contract.TICKET_FIELDS)


@pytest.mark.parametrize("bad", [
    {**SAMPLES[0], "tenant_id": "borealis"},
    {k: v for k, v in SAMPLES[0].items() if k != "priority"},
    {**SAMPLES[0], "priority": 1},
])
def test_non_canonical_payload_is_refused(bad):
    with pytest.raises(ValueError):
        contract.content_hash(bad)


def _issue(**kw):
    args = dict(namespace="t-ns", user_id="alice", tenant_id="aurora", proposal_id="p1",
                content_hash_=contract.content_hash(SAMPLES[0]), idempotency_key="proposal-p1", ttl_s=120)
    args.update(kw)
    return contract.issue_grant(SECRET, **args)


def _verify(grant, **kw):
    args = dict(namespace="t-ns", user_id="alice", tenant_id="aurora",
                body_hash=contract.content_hash(SAMPLES[0]), idempotency_key="proposal-p1")
    args.update(kw)
    return contract.verify_grant(SECRET, grant, **args)


def test_grant_roundtrip_carries_iss_aud_action():
    claims = _verify(_issue())
    assert claims["iss"] == contract.GRANT_ISSUER and claims["aud"] == contract.GRANT_AUDIENCE
    assert claims["action"] == contract.ACTION_CREATE_TICKET and claims["pst"] == "confirming"
    assert claims["sub"] == "alice" and claims["tid"] == "aurora" and claims["pid"] == "p1"


@pytest.mark.parametrize("issue_kw,verify_kw,reason", [
    ({"issuer": "evil"}, {}, "wrong_issuer"),
    ({"audience": "other"}, {}, "wrong_audience"),
    ({}, {"audience": "other"}, "wrong_audience"),
    ({"action": "ticket.delete"}, {}, "wrong_action"),
    ({"proposal_status": "cancelled"}, {}, "proposal_not_confirmed"),
    ({"proposal_status": "superseded"}, {}, "proposal_not_confirmed"),
    ({"now": time.time() - 3600}, {}, "expired"),
    ({"now": time.time() + 3600}, {}, "issued_in_future"),
    ({"ttl_s": contract.MAX_GRANT_TTL_S + 1}, {}, "ttl_too_long"),
    ({}, {"namespace": "t-other"}, "namespace_mismatch"),
    ({}, {"user_id": "anton"}, "user_mismatch"),
    ({}, {"tenant_id": "borealis"}, "tenant_mismatch"),
    ({}, {"idempotency_key": "proposal-p2"}, "idempotency_key_mismatch"),
    ({}, {"body_hash": contract.content_hash(SAMPLES[1])}, "content_mismatch"),
])
def test_grant_rejections(issue_kw, verify_kw, reason):
    with pytest.raises(contract.GrantError) as e:
        _verify(_issue(**issue_kw), **verify_kw)
    assert e.value.reason == reason


def test_grant_signature_and_format():
    g = _issue()
    head, body, sig = g.split(".")
    with pytest.raises(contract.GrantError, match="bad_signature"):
        contract.verify_grant(b"y" * 48, g, namespace="t-ns", user_id="alice", tenant_id="aurora",
                              body_hash=contract.content_hash(SAMPLES[0]), idempotency_key="proposal-p1")
    with pytest.raises(contract.GrantError, match="bad_signature"):
        _verify(".".join([head, _issue(user_id="boris").split(".")[1], sig]))
    for bad in (None, "", "v2." + body + "." + sig, "garbage", "v1." + "a" * 5000 + ".x"):
        with pytest.raises(contract.GrantError):
            _verify(bad)


def test_secret_rules():
    assert contract.load_secret(None) is None
    assert contract.load_secret("") is None
    assert contract.load_secret("short-secret") is None
    assert contract.load_secret("x" * contract.MIN_SECRET_LEN) is not None
    with pytest.raises(contract.GrantError, match="secret_not_configured"):
        contract.verify_grant(None, _issue(), namespace="t-ns", user_id="alice", tenant_id="aurora",
                              body_hash="0" * 64, idempotency_key="proposal-p1")
    with pytest.raises(contract.GrantError, match="secret_not_configured"):
        contract.issue_grant(b"", namespace="n", user_id="u", tenant_id="t", proposal_id="p",
                             content_hash_="h", idempotency_key="k", ttl_s=60)


def test_settings_have_no_default_secret_and_do_not_leak_it(monkeypatch):
    monkeypatch.delenv("TICKET_GRANT_SECRET", raising=False)
    assert Settings(_env_file=None).ticket_grant_secret is None
    value = secrets.token_urlsafe(48)
    monkeypatch.setenv("TICKET_GRANT_SECRET", value)
    s = Settings(_env_file=None)
    assert s.ticket_grant_secret.get_secret_value() == value
    assert value not in repr(s) and value not in str(s.model_dump()) and value not in s.model_dump_json()


def _client(tmp_path, **kw) -> TestClient:
    app = create_app(seed_path=ROOT / "data" / "service_state.json", state_dir=tmp_path,
                     user_tokens={"tok-a": "alice"}, admin_token="adm-x", **kw)
    return TestClient(app)


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_domain_service_fails_closed_without_secret(tmp_path, secret):
    c = _client(tmp_path, test_mode=True, grant_secret=secret)
    g = contract.issue_grant(SECRET, namespace="default", user_id="alice", tenant_id="aurora", proposal_id="p",
                             content_hash_=contract.content_hash(SAMPLES[0]), idempotency_key="k", ttl_s=60)
    r = c.post("/v1/tickets", json=SAMPLES[0],
               headers={"Authorization": "Bearer tok-a", "Idempotency-Key": "k", contract.GRANT_HEADER: g})
    assert r.status_code == 503
    assert c.get("/v1/admin/state", headers={"X-Admin-Token": "adm-x"}).json()["idempotency_keys"] == 0


def test_production_mode_has_no_fixture_endpoint_and_no_namespaces(tmp_path):
    secret = secrets.token_urlsafe(48)
    c = _client(tmp_path, test_mode=False, grant_secret=secret)
    admin = {"X-Admin-Token": "adm-x"}
    assert c.post("/v1/admin/tickets", json={"user_id": "alice", "ticket": SAMPLES[0]}, headers=admin).status_code == 404
    assert c.get("/v1/me", headers={"Authorization": "Bearer tok-a", "X-Namespace": "t-x"}).status_code == 400
    key = "proposal-p"
    g = contract.issue_grant(secret.encode(), namespace="default", user_id="alice", tenant_id="aurora",
                             proposal_id="p", content_hash_=contract.content_hash(SAMPLES[0]),
                             idempotency_key=key, ttl_s=60)
    h = {"Authorization": "Bearer tok-a", "Idempotency-Key": key}
    assert c.post("/v1/tickets", json=SAMPLES[0], headers=h).status_code == 403
    r = c.post("/v1/tickets", json=SAMPLES[0], headers={**h, contract.GRANT_HEADER: g})
    assert r.status_code == 201
    assert all(secret not in x.text for x in (r, c.get("/health"), c.get("/v1/admin/state", headers=admin)))
