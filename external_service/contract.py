from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from collections.abc import Mapping

GRANT_VERSION = "v1"
GRANT_HEADER = "X-Ticket-Grant"
GRANT_ISSUER = "nimbusdesk-agent"
GRANT_AUDIENCE = "nimbusdesk-domain"
ACTION_CREATE_TICKET = "ticket.create"
GRANT_PROPOSAL_STATUS = "confirming"
MIN_SECRET_LEN = 32
MAX_GRANT_TTL_S = 300
CLOCK_SKEW_S = 5
MAX_GRANT_LEN = 4096
TICKET_FIELDS = ("service_id", "subject", "description", "priority")


class GrantError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def canonical_ticket_payload(payload: Mapping) -> dict:
    keys = set(payload)
    if keys != set(TICKET_FIELDS):
        raise ValueError(f"ticket payload must have exactly the fields {list(TICKET_FIELDS)}")
    out = {}
    for k in TICKET_FIELDS:
        v = payload[k]
        if not isinstance(v, str):
            raise ValueError(f"ticket field {k!r} must be a string")
        out[k] = v
    return out


def content_hash(payload: Mapping) -> str:
    canon = canonical_ticket_payload(payload)
    return hashlib.sha256(json.dumps(canon, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def load_secret(raw: str | None) -> bytes | None:
    if not raw:
        return None
    raw = raw.strip()
    if len(raw) < MIN_SECRET_LEN:
        return None
    return raw.encode("utf-8")


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64d(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _sign(secret: bytes, signing_input: str) -> str:
    return _b64e(hmac.new(secret, signing_input.encode("ascii"), hashlib.sha256).digest())


def issue_grant(secret: bytes, *, namespace: str, user_id: str, tenant_id: str, proposal_id: str,
                content_hash_: str, idempotency_key: str, ttl_s: int, now: float | None = None,
                issuer: str = GRANT_ISSUER, audience: str = GRANT_AUDIENCE,
                action: str = ACTION_CREATE_TICKET, proposal_status: str = GRANT_PROPOSAL_STATUS) -> str:
    if not secret:
        raise GrantError("secret_not_configured")
    now = int(time.time() if now is None else now)
    claims = {
        "v": 1, "iss": issuer, "aud": audience, "action": action,
        "ns": namespace, "sub": user_id, "tid": tenant_id,
        "pid": proposal_id, "pst": proposal_status, "h": content_hash_, "key": idempotency_key,
        "iat": now, "exp": now + int(ttl_s),
    }
    body = _b64e(json.dumps(claims, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{GRANT_VERSION}.{body}"
    return f"{signing_input}.{_sign(secret, signing_input)}"


def verify_grant(secret: bytes | None, grant: str | None, *, namespace: str, user_id: str, tenant_id: str,
                 body_hash: str, idempotency_key: str, now: float | None = None,
                 audience: str = GRANT_AUDIENCE, issuers: frozenset[str] = frozenset({GRANT_ISSUER})) -> dict:
    if not secret:
        raise GrantError("secret_not_configured")
    if not grant:
        raise GrantError("missing_grant")
    if len(grant) > MAX_GRANT_LEN:
        raise GrantError("malformed_grant")
    parts = grant.split(".")
    if len(parts) != 3 or parts[0] != GRANT_VERSION:
        raise GrantError("malformed_grant")
    signing_input = f"{parts[0]}.{parts[1]}"
    if not hmac.compare_digest(_sign(secret, signing_input), parts[2]):
        raise GrantError("bad_signature")
    try:
        claims = json.loads(_b64d(parts[1]))
    except (ValueError, UnicodeDecodeError):
        raise GrantError("malformed_grant") from None
    if not isinstance(claims, dict) or claims.get("v") != 1:
        raise GrantError("malformed_grant")
    for k in ("iss", "aud", "action", "ns", "sub", "tid", "pid", "pst", "h", "key"):
        if not isinstance(claims.get(k), str):
            raise GrantError("malformed_grant")
    for k in ("iat", "exp"):
        if not isinstance(claims.get(k), int) or isinstance(claims.get(k), bool):
            raise GrantError("malformed_grant")
    now = time.time() if now is None else now
    if claims["iss"] not in issuers:
        raise GrantError("wrong_issuer")
    if claims["aud"] != audience:
        raise GrantError("wrong_audience")
    if claims["action"] != ACTION_CREATE_TICKET:
        raise GrantError("wrong_action")
    if claims["iat"] > now + CLOCK_SKEW_S:
        raise GrantError("issued_in_future")
    if claims["exp"] <= now - CLOCK_SKEW_S or claims["exp"] <= claims["iat"]:
        raise GrantError("expired")
    if claims["exp"] - claims["iat"] > MAX_GRANT_TTL_S:
        raise GrantError("ttl_too_long")
    if claims["ns"] != namespace:
        raise GrantError("namespace_mismatch")
    if not hmac.compare_digest(claims["sub"].encode(), user_id.encode()):
        raise GrantError("user_mismatch")
    if not hmac.compare_digest(claims["tid"].encode(), tenant_id.encode()):
        raise GrantError("tenant_mismatch")
    if claims["pst"] != GRANT_PROPOSAL_STATUS:
        raise GrantError("proposal_not_confirmed")
    if not hmac.compare_digest(claims["key"].encode(), idempotency_key.encode()):
        raise GrantError("idempotency_key_mismatch")
    if not hmac.compare_digest(claims["h"].encode(), body_hash.encode()):
        raise GrantError("content_mismatch")
    return claims
