from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass

import httpx

from app.config import get_settings
from external_service.contract import GRANT_HEADER


@dataclass
class ExternalError(Exception):
    code: str
    message: str
    status: int | None = None
    retryable: bool = False
    outcome_unknown: bool = False

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


class ExternalClient:
    def __init__(
        self,
        base_url: str | None = None,
        timeout_s: float = 5.0,
        write_timeout_s: float = 4.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.base_url = (base_url or get_settings().external_service_url).rstrip("/")
        self.timeout_s = timeout_s
        self.write_timeout_s = write_timeout_s
        self.max_retries = max_retries
        self._client = httpx.AsyncClient(base_url=self.base_url, transport=transport, timeout=timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _headers(token: str, namespace: str, extra: dict | None = None) -> dict:
        h = {"Authorization": f"Bearer {token}"}
        if namespace and namespace != "default":
            h["X-Namespace"] = namespace
        if extra:
            h.update(extra)
        return h

    @staticmethod
    def _error_from_response(resp: httpx.Response) -> ExternalError:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        code = {
            401: "unauthenticated",
            403: "forbidden",
            404: "not_found",
            409: "conflict",
            422: "invalid_argument",
            429: "rate_limited",
        }.get(resp.status_code, "upstream_error")
        return ExternalError(code, str(detail)[:300], resp.status_code, retryable=resp.status_code >= 500 or resp.status_code == 429)

    async def _backoff(self, attempt: int, deadline: float | None) -> None:
        delay = min(2.0, 0.2 * (2**attempt)) * (0.5 + random.random() / 2)
        if deadline is not None and time.monotonic() + delay >= deadline:
            raise ExternalError("deadline_exceeded", "Request deadline exceeded while retrying", retryable=False)
        await asyncio.sleep(delay)

    async def get(
        self, path: str, token: str, namespace: str = "default", params: dict | None = None, deadline: float | None = None
    ) -> dict:
        last: ExternalError | None = None
        for attempt in range(self.max_retries + 1):
            timeout = self.timeout_s
            if deadline is not None:
                timeout = max(0.1, min(timeout, deadline - time.monotonic()))
            try:
                resp = await self._client.get(path, params=params, headers=self._headers(token, namespace), timeout=timeout)
            except httpx.TimeoutException:
                last = ExternalError("timeout", "Domain service timed out", retryable=True)
            except httpx.TransportError as exc:
                last = ExternalError("unavailable", f"Domain service unavailable: {type(exc).__name__}", retryable=True)
            else:
                if resp.status_code < 400:
                    return resp.json()
                last = self._error_from_response(resp)
            if not last.retryable or attempt == self.max_retries:
                break
            await self._backoff(attempt, deadline)
        assert last is not None
        raise last

    async def me(self, token: str, namespace: str = "default") -> dict:
        return await self.get("/v1/me", token, namespace)

    async def create_ticket(
        self, token: str, namespace: str, body: dict, idempotency_key: str, deadline: float | None = None,
        grant: str | None = None,
    ) -> tuple[dict, int]:
        extra = {"Idempotency-Key": idempotency_key}
        if grant:
            extra[GRANT_HEADER] = grant
        last: ExternalError | None = None
        unknown = False
        for attempt in range(self.max_retries + 1):
            timeout = self.write_timeout_s
            if deadline is not None:
                timeout = max(0.1, min(timeout, deadline - time.monotonic()))
            try:
                resp = await self._client.post(
                    "/v1/tickets",
                    json=body,
                    headers=self._headers(token, namespace, extra),
                    timeout=timeout,
                )
            except httpx.TimeoutException:
                unknown = True
                last = ExternalError("timeout", "No response to ticket creation (outcome unknown)", retryable=True)
            except httpx.TransportError as exc:
                unknown = True
                last = ExternalError("unavailable", f"Connection failed: {type(exc).__name__}", retryable=True)
            else:
                if resp.status_code < 400:
                    return resp.json(), attempt + 1
                last = self._error_from_response(resp)
                if resp.status_code == 504:
                    unknown = True
            if not last.retryable or attempt == self.max_retries:
                break
            try:
                await self._backoff(attempt, deadline)
            except ExternalError:
                break
        assert last is not None
        last.outcome_unknown = unknown and last.retryable
        raise last


_client: ExternalClient | None = None


def get_external_client() -> ExternalClient:
    global _client
    if _client is None:
        from app.config import get_agent_config

        ext = get_agent_config().external
        _client = ExternalClient(timeout_s=ext.timeout_s, write_timeout_s=ext.write_timeout_s, max_retries=ext.max_retries)
    return _client


def set_external_client(client: ExternalClient | None) -> None:
    global _client
    _client = client
