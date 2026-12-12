from __future__ import annotations

import hashlib
import json
import os
import secrets

from fastapi.testclient import TestClient

from app.config import ROOT, Settings
from external_service import contract

_prev = os.environ.get("EXTERNAL_NO_AUTOAPP")
os.environ["EXTERNAL_NO_AUTOAPP"] = "1"
try:
    from external_service.main import create_app as create_external, migrate_idempotency_hashes
finally:
    if _prev is None:
        os.environ.pop("EXTERNAL_NO_AUTOAPP", None)
    else:
        os.environ["EXTERNAL_NO_AUTOAPP"] = _prev

SEED = ROOT / "data" / "service_state.json"
ADMIN = {"X-Admin-Token": "adm-x"}
ALICE = {"Authorization": "Bearer tok-a"}
BODY = {"service_id": "upload", "subject": "Не грузится «отчёт»", "description": "Ошибка загрузки — 🚀 ёЁ", "priority": "P2"}


def _external(tmp_path, **kw) -> TestClient:
    kw.setdefault("grant_secret", secrets.token_urlsafe(48))
    return TestClient(create_external(seed_path=SEED, state_dir=tmp_path, user_tokens={"tok-a": "alice"},
                                      admin_token="adm-x", **kw))


def _paths(app) -> set[tuple[str, str]]:
    return {(m, r.path) for r in app.routes for m in getattr(r, "methods", ())}


def test_test_mode_defaults_to_false(tmp_path, monkeypatch):
    monkeypatch.delenv("TEST_MODE", raising=False)
    assert Settings(_env_file=None).test_mode is False
    assert _external(tmp_path).get("/health").json()["test_mode"] is False
    monkeypatch.setenv("TEST_MODE", "true")
    assert Settings(_env_file=None).test_mode is True
    assert _external(tmp_path).get("/health").json()["test_mode"] is True


def test_external_production_registers_no_test_routes(tmp_path):
    c = _external(tmp_path, test_mode=False)
    for method, path, kw in [
        ("post", "/v1/admin/tickets", {"json": {"user_id": "alice", "ticket": BODY}}),
        ("post", "/v1/admin/namespaces/t-x/reset", {}),
        ("post", "/v1/admin/faults", {"json": {"fault": "write_error_500"}}),
        ("delete", "/v1/admin/namespaces/t-x", {}),
    ]:
        assert getattr(c, method)(path, headers=ADMIN, **kw).status_code == 404, path
    assert c.get("/v1/me", headers={**ALICE, "X-Namespace": "t-x"}).status_code == 400
    assert c.post("/v1/admin/seed", headers=ADMIN).status_code == 200
    assert c.get("/v1/admin/state", headers=ADMIN).status_code == 200


def test_external_test_mode_routes_and_removed_items(tmp_path):
    c = _external(tmp_path, test_mode=True)
    h = {**ADMIN, "X-Namespace": "t-x"}
    assert c.post("/v1/admin/namespaces/t-x/reset", headers=ADMIN).status_code == 200
    assert c.post("/v1/admin/faults", json={"fault": "write_error_500", "count": 0}, headers=h).status_code == 200
    assert c.post("/v1/admin/faults", json={"fault": "read_slow"}, headers=h).status_code == 422
    assert c.delete("/v1/admin/namespaces/t-x", headers=ADMIN).status_code in (404, 405)
    assert c.post("/v1/admin/faults", json={"fault": "write_error_500"}).status_code == 403


def test_app_registers_fault_routes_only_in_test_mode(monkeypatch):
    from app.config import get_settings
    from app.main import create_app

    for flag, expected in (("false", False), ("true", True)):
        monkeypatch.setenv("TEST_MODE", flag)
        get_settings.cache_clear()
        paths = _paths(create_app())
        assert (("POST", "/v1/admin/faults") in paths) is expected
        assert (("DELETE", "/v1/admin/faults/{namespace}") in paths) is expected
        assert ("POST", "/v1/admin/memory/rebuild") in paths
        assert ("POST", "/v1/admin/reindex") not in paths
    get_settings.cache_clear()


def test_legacy_unicode_idempotency_entry_still_replays(tmp_path):
    secret = secrets.token_urlsafe(48)
    assert _external(tmp_path, test_mode=False, grant_secret=secret).get("/v1/me", headers=ALICE).status_code == 200
    path = tmp_path / "default.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    legacy = hashlib.sha256(json.dumps(BODY, sort_keys=True).encode()).hexdigest()
    assert legacy != contract.content_hash(BODY)
    state["tickets"].append({"ticket_id": "T999", "user_id": "alice", "tenant_id": "aurora", **BODY,
                             "status": "open", "_idempotency_key": "proposal-old"})
    state["_idempotency"]["alice:proposal-old"] = {"ticket_id": "T999", "body_hash": legacy}
    state["_idempotency"]["alice:corrupt"] = {"ticket_id": "T999", "body_hash": "0" * 64}
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    c = _external(tmp_path, test_mode=False, grant_secret=secret)

    def post(body):
        g = contract.issue_grant(secret.encode(), namespace="default", user_id="alice", tenant_id="aurora",
                                 proposal_id="old", content_hash_=contract.content_hash(body),
                                 idempotency_key="proposal-old", ttl_s=60)
        return c.post("/v1/tickets", json=body,
                      headers={**ALICE, "Idempotency-Key": "proposal-old", contract.GRANT_HEADER: g})

    r = post(BODY)
    assert r.status_code == 200 and r.json()["ticket_id"] == "T999" and r.json()["idempotent_replay"]
    assert post({**BODY, "priority": "P1"}).status_code == 409
    saved = json.loads(path.read_text(encoding="utf-8"))
    entries = saved["_idempotency"]
    assert entries["alice:proposal-old"] == {"ticket_id": "T999", "body_hash": contract.content_hash(BODY), "hash_v": 2}
    assert entries["alice:corrupt"] == {"ticket_id": "T999", "body_hash": "0" * 64}
    assert migrate_idempotency_hashes(saved) == 0
    assert sum(t["ticket_id"] == "T999" for t in saved["tickets"]) == 1
