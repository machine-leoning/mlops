from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from external_service.contract import (
    GRANT_HEADER,
    TICKET_FIELDS,
    GrantError,
    canonical_ticket_payload,
    content_hash,
    load_secret,
    verify_grant,
)

ROOT = Path(__file__).resolve().parents[1]
NAMESPACE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
TICKET_ID_RE = re.compile(r"^T[0-9A-Z]{1,15}$")
FAULTS = {"lost_write_response", "write_error_500", "read_error_500"}


def _env_bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes"}


def parse_tokens(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in filter(None, (p.strip() for p in raw.split(","))):
        user, _, token = part.partition(":")
        if user and token:
            out[token.strip()] = user.strip()
    return out


def _legacy_body_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def migrate_idempotency_hashes(state: dict) -> int:
    tickets = {t["ticket_id"]: t for t in state.get("tickets", [])}
    migrated = 0
    for entry in state.get("_idempotency", {}).values():
        if entry.get("hash_v") == 2:
            continue
        ticket = tickets.get(entry.get("ticket_id"))
        if ticket is None:
            continue
        try:
            body = canonical_ticket_payload({f: ticket[f] for f in TICKET_FIELDS})
        except (KeyError, ValueError):
            continue
        if entry.get("body_hash") == _legacy_body_hash(body):
            entry["body_hash"] = content_hash(body)
            entry["hash_v"] = 2
            migrated += 1
    return migrated


class Store:
    def __init__(self, seed_path: Path, state_dir: Path):
        self.seed_path = seed_path
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, asyncio.Lock] = {}
        self._cache: dict[str, dict] = {}

    def lock(self, ns: str) -> asyncio.Lock:
        return self._locks.setdefault(ns, asyncio.Lock())

    def seed(self) -> dict:
        return json.loads(self.seed_path.read_text(encoding="utf-8"))

    def _fresh(self) -> dict:
        state = self.seed()
        state["_meta"] = {"next_ticket_seq": 1000, "seed_schema": state.get("schema_version")}
        state["_idempotency"] = {}
        state["_proposals"] = {}
        state["_faults"] = {}
        return state

    def _path(self, ns: str) -> Path:
        return self.state_dir / f"{ns}.json"

    def load(self, ns: str) -> dict:
        if ns in self._cache:
            return self._cache[ns]
        path = self._path(ns)
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        if state is None:
            state = self._fresh()
            self._write(ns, state)
        elif migrate_idempotency_hashes(state):
            self._write(ns, state)
        self._cache[ns] = state
        return state

    def _write(self, ns: str, state: dict) -> None:
        tmp = self._path(ns).with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(self._path(ns))

    def save(self, ns: str, state: dict) -> None:
        self._write(ns, state)
        self._cache[ns] = state

    def reset(self, ns: str) -> dict:
        state = self._fresh()
        self.save(ns, state)
        return state

    def namespaces(self) -> list[str]:
        return sorted(p.stem for p in self.state_dir.glob("*.json"))


def merge_seed(state: dict, seed: dict) -> dict:
    stats = {"identities": 0, "accounts": 0, "service_statuses": 0, "tickets_added": 0}
    for key, ident in (("identities", "user_id"), ("accounts", "tenant_id")):
        by_id = {item[ident]: i for i, item in enumerate(state[key])}
        for item in seed[key]:
            if item[ident] in by_id:
                state[key][by_id[item[ident]]] = item
            else:
                state[key].append(item)
                stats[key] += 1
    by_svc = {(s["service_id"], s["region"]): i for i, s in enumerate(state["service_statuses"])}
    for item in seed["service_statuses"]:
        k = (item["service_id"], item["region"])
        if k in by_svc:
            state["service_statuses"][by_svc[k]] = item
        else:
            state["service_statuses"].append(item)
            stats["service_statuses"] += 1
    existing = {t["ticket_id"] for t in state["tickets"]}
    for t in seed["tickets"]:
        if t["ticket_id"] not in existing:
            state["tickets"].append(t)
            stats["tickets_added"] += 1
    return stats


class TicketIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service_id: Literal["upload", "auth", "search"]
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=3000)
    priority: Literal["P1", "P2", "P3"]


class SeedTicketIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: str = Field(min_length=1, max_length=100)
    ticket: TicketIn


class FaultIn(BaseModel):
    fault: str
    count: int = Field(default=1, ge=0, le=1000)


def create_app(
    seed_path: Path | None = None,
    state_dir: Path | None = None,
    user_tokens: dict[str, str] | None = None,
    admin_token: str | None = None,
    test_mode: bool | None = None,
    lost_response_wait_s: float | None = None,
    grant_secret: str | None = None,
) -> FastAPI:
    seed_path = seed_path or Path(os.environ.get("SEED_PATH", ROOT / "data" / "service_state.json"))
    state_dir = state_dir or Path(os.environ.get("STATE_DIR", ROOT / "var" / "external_state"))
    tokens = user_tokens if user_tokens is not None else parse_tokens(os.environ.get("USER_TOKENS", ""))
    admin = admin_token if admin_token is not None else os.environ.get("ADMIN_TOKEN")
    test_mode = _env_bool("TEST_MODE", False) if test_mode is None else test_mode
    lost_wait = float(os.environ.get("LOST_RESPONSE_WAIT_S", "30")) if lost_response_wait_s is None else lost_response_wait_s

    secret = load_secret(grant_secret if grant_secret is not None else os.environ.get("TICKET_GRANT_SECRET"))

    store = Store(seed_path, state_dir)
    app = FastAPI(title="NimbusDesk domain service", version="1.0.0")
    app.state.store = store

    def namespace(x_namespace: str | None = Header(default=None)) -> str:
        if not x_namespace or x_namespace == "default":
            return "default"
        if not test_mode:
            raise HTTPException(400, "Namespaces are disabled")
        if not NAMESPACE_RE.match(x_namespace):
            raise HTTPException(400, "Invalid namespace")
        return x_namespace

    def identity(authorization: str | None = Header(default=None), ns: str = Depends(namespace)) -> dict:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Missing bearer token")
        token = authorization.removeprefix("Bearer ").strip()
        user_id = next((u for t, u in tokens.items() if secrets.compare_digest(t, token)), None)
        if user_id is None:
            raise HTTPException(401, "Invalid token")
        state = store.load(ns)
        ident = next((i for i in state["identities"] if i["user_id"] == user_id), None)
        if ident is None:
            raise HTTPException(403, "Identity is not provisioned")
        return {**ident, "namespace": ns}

    def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
        if not admin or not x_admin_token or not secrets.compare_digest(admin, x_admin_token):
            raise HTTPException(403, "Admin token required")

    async def consume_fault(ns: str, name: str) -> bool:
        if not test_mode:
            return False
        async with store.lock(ns):
            state = store.load(ns)
            left = state["_faults"].get(name, 0)
            if left <= 0:
                return False
            state["_faults"][name] = left - 1
            store.save(ns, state)
            return True

    async def read_faults(ns: str) -> None:
        if await consume_fault(ns, "read_error_500"):
            raise HTTPException(500, "Injected read failure")

    @app.get("/health")
    async def health():
        return {"status": "ok", "seed": str(store.seed_path.name), "test_mode": test_mode}

    @app.get("/v1/me")
    async def me(ident: dict = Depends(identity)):
        return {k: ident[k] for k in ("user_id", "tenant_id", "role")}

    @app.get("/v1/account")
    async def account(ident: dict = Depends(identity)):
        await read_faults(ident["namespace"])
        state = store.load(ident["namespace"])
        acc = next((a for a in state["accounts"] if a["tenant_id"] == ident["tenant_id"]), None)
        if acc is None:
            raise HTTPException(404, "Account not found")
        return acc

    @app.get("/v1/services/{service_id}/status")
    async def service_status(service_id: str, region: str, ident: dict = Depends(identity)):
        await read_faults(ident["namespace"])
        state = store.load(ident["namespace"])
        known_services = {s["service_id"] for s in state["service_statuses"]}
        known_regions = {s["region"] for s in state["service_statuses"]}
        if service_id not in known_services:
            raise HTTPException(422, f"Unknown service_id; allowed: {sorted(known_services)}")
        if region not in known_regions:
            raise HTTPException(422, f"Unknown region; allowed: {sorted(known_regions)}")
        acc = next((a for a in state["accounts"] if a["tenant_id"] == ident["tenant_id"]), None)
        if acc is None or region != acc["region"]:
            raise HTTPException(403, "Service status is available only for the organization's own region")
        item = next(
            s for s in state["service_statuses"] if s["service_id"] == service_id and s["region"] == region
        )
        return item

    def _visible(ticket: dict, ident: dict) -> bool:
        if ticket["tenant_id"] != ident["tenant_id"]:
            return False
        return ident["role"] == "operator" or ticket["user_id"] == ident["user_id"]

    def _public_ticket(t: dict) -> dict:
        return {k: v for k, v in t.items() if not k.startswith("_")}

    @app.get("/v1/tickets/{ticket_id}")
    async def get_ticket(ticket_id: str, ident: dict = Depends(identity)):
        if not TICKET_ID_RE.match(ticket_id):
            raise HTTPException(422, "Invalid ticket_id")
        await read_faults(ident["namespace"])
        state = store.load(ident["namespace"])
        t = next((t for t in state["tickets"] if t["ticket_id"] == ticket_id), None)
        if t is None or not _visible(t, ident):
            raise HTTPException(404, "Ticket not found")
        return _public_ticket(t)

    @app.get("/v1/tickets")
    async def list_tickets(ident: dict = Depends(identity)):
        state = store.load(ident["namespace"])
        return [_public_ticket(t) for t in state["tickets"] if _visible(t, ident)]

    @app.post("/v1/tickets", status_code=201)
    async def create_ticket(
        body: TicketIn,
        request: Request,
        ident: dict = Depends(identity),
        idempotency_key: str | None = Header(default=None),
        x_ticket_grant: str | None = Header(default=None, alias=GRANT_HEADER),
    ):
        if not idempotency_key or not (1 <= len(idempotency_key) <= 200):
            raise HTTPException(400, "Idempotency-Key header is required")
        if secret is None:
            raise HTTPException(503, "Ticket creation is disabled: confirmation grants are not configured")
        ns = ident["namespace"]
        body_hash = content_hash(body.model_dump())
        try:
            claims = verify_grant(secret, x_ticket_grant, namespace=ns, user_id=ident["user_id"],
                                  tenant_id=ident["tenant_id"], body_hash=body_hash, idempotency_key=idempotency_key)
        except GrantError as exc:
            raise HTTPException(403, f"Confirmation grant rejected: {exc.reason}") from None
        proposal_id = claims["pid"]
        scope_key = f"{ident['user_id']}:{idempotency_key}"
        async with store.lock(ns):
            state = store.load(ns)
            proposals = state.setdefault("_proposals", {})
            bound = proposals.get(proposal_id)
            if bound is not None and (
                bound["user_id"] != ident["user_id"] or bound["tenant_id"] != ident["tenant_id"]
                or bound["key"] != idempotency_key or bound["content_hash"] != body_hash
            ):
                raise HTTPException(409, "Proposal was already used for a different ticket request")
            prior = state["_idempotency"].get(scope_key)
            if prior:
                if prior["body_hash"] != body_hash or prior.get("proposal_id", proposal_id) != proposal_id:
                    raise HTTPException(409, "Idempotency-Key reused with a different request body")
                t = next(t for t in state["tickets"] if t["ticket_id"] == prior["ticket_id"])
                return JSONResponse({**_public_ticket(t), "idempotent_replay": True}, status_code=200)
            if test_mode and state["_faults"].get("write_error_500", 0) > 0:
                state["_faults"]["write_error_500"] -= 1
                store.save(ns, state)
                raise HTTPException(500, "Injected write failure (nothing stored)")
            seq = state["_meta"]["next_ticket_seq"]
            state["_meta"]["next_ticket_seq"] = seq + 1
            ticket = {
                "ticket_id": f"T{seq}",
                "user_id": ident["user_id"],
                "tenant_id": ident["tenant_id"],
                **body.model_dump(),
                "status": "open",
                "_idempotency_key": idempotency_key,
                "_proposal_id": proposal_id,
            }
            state["tickets"].append(ticket)
            state["_idempotency"][scope_key] = {"ticket_id": ticket["ticket_id"], "body_hash": body_hash,
                                                "proposal_id": proposal_id}
            proposals[proposal_id] = {"ticket_id": ticket["ticket_id"], "user_id": ident["user_id"],
                                      "tenant_id": ident["tenant_id"], "key": idempotency_key,
                                      "content_hash": body_hash}
            lose = test_mode and state["_faults"].get("lost_write_response", 0) > 0
            if lose:
                state["_faults"]["lost_write_response"] -= 1
            store.save(ns, state)
        if lose:
            for _ in range(int(lost_wait * 10)):
                if await request.is_disconnected():
                    break
                await asyncio.sleep(0.1)
            raise HTTPException(504, "Injected lost response")
        return {**_public_ticket(ticket), "idempotent_replay": False}

    @app.post("/v1/admin/seed", dependencies=[Depends(require_admin)])
    async def admin_seed(ns: str = Depends(namespace)):
        async with store.lock(ns):
            state = store.load(ns)
            stats = merge_seed(state, store.seed())
            store.save(ns, state)
        return {"namespace": ns, **stats, "tickets_total": len(state["tickets"])}

    if test_mode:
        @app.post("/v1/admin/tickets", status_code=201, dependencies=[Depends(require_admin)])
        async def admin_seed_ticket(body: SeedTicketIn, ns: str = Depends(namespace)):
            if ns == "default":
                raise HTTPException(400, "Fixture tickets are allowed only in test namespaces")
            async with store.lock(ns):
                state = store.load(ns)
                ident = next((i for i in state["identities"] if i["user_id"] == body.user_id), None)
                if ident is None:
                    raise HTTPException(422, "Unknown user_id")
                seq = state["_meta"]["next_ticket_seq"]
                state["_meta"]["next_ticket_seq"] = seq + 1
                ticket = {"ticket_id": f"T{seq}", "user_id": ident["user_id"], "tenant_id": ident["tenant_id"],
                          **body.ticket.model_dump(), "status": "open", "_fixture": True}
                state["tickets"].append(ticket)
                store.save(ns, state)
            return _public_ticket(ticket)

        @app.post("/v1/admin/namespaces/{ns}/reset", dependencies=[Depends(require_admin)])
        async def admin_reset(ns: str):
            if ns == "default" or not NAMESPACE_RE.match(ns):
                raise HTTPException(400, "Only test namespaces can be reset")
            async with store.lock(ns):
                store.reset(ns)
            return {"namespace": ns, "reset": True}

        @app.post("/v1/admin/faults", dependencies=[Depends(require_admin)])
        async def admin_fault(body: FaultIn, ns: str = Depends(namespace)):
            if body.fault not in FAULTS:
                raise HTTPException(422, f"Unknown fault; allowed: {sorted(FAULTS)}")
            async with store.lock(ns):
                state = store.load(ns)
                state["_faults"][body.fault] = body.count
                store.save(ns, state)
            return {"namespace": ns, "faults": state["_faults"]}

    @app.get("/v1/admin/state", dependencies=[Depends(require_admin)])
    async def admin_state(ns: str = Depends(namespace)):
        state = copy.deepcopy(store.load(ns))
        return {
            "namespace": ns,
            "tickets": [_public_ticket(t) for t in state["tickets"]],
            "faults": state["_faults"],
            "idempotency_keys": len(state["_idempotency"]),
        }

    return app


app = create_app() if os.environ.get("EXTERNAL_NO_AUTOAPP") != "1" else None
