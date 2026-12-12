from __future__ import annotations

import re
import secrets
import time

from fastapi import Header, HTTPException

from app.agent.state import Identity
from app.config import get_settings
from app.services.external_api import ExternalError, get_external_client

NAMESPACE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_cache: dict[tuple[str, str], tuple[float, dict]] = {}
TTL_S = 30.0


def resolve_namespace(x_namespace: str | None) -> str:
    if not x_namespace or x_namespace == "default":
        return "default"
    if not get_settings().test_mode:
        raise HTTPException(400, "Namespaces are disabled outside test mode")
    if not NAMESPACE_RE.match(x_namespace):
        raise HTTPException(400, "Invalid namespace")
    return x_namespace


async def current_identity(authorization: str | None = Header(default=None),
                           x_namespace: str | None = Header(default=None)) -> Identity:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    token = authorization.removeprefix("Bearer ").strip()
    ns = resolve_namespace(x_namespace)
    key = (token, ns)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < TTL_S:
        me = hit[1]
    else:
        try:
            me = await get_external_client().me(token, ns)
        except ExternalError as exc:
            if exc.status in (401, 403):
                raise HTTPException(401, "Invalid token") from exc
            raise HTTPException(503, f"Identity service unavailable: {exc.code}") from exc
        _cache[key] = (time.monotonic(), me)
    return Identity(user_id=me["user_id"], tenant_id=me["tenant_id"], role=me["role"], token=token, namespace=ns)


def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    admin = get_settings().admin_token
    if not admin or not x_admin_token or not secrets.compare_digest(admin, x_admin_token):
        raise HTTPException(403, "Admin token required")
