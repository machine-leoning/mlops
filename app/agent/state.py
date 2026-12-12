from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from uuid import UUID

from app.config import AgentConfig

Emit = Callable[[str, dict], Awaitable[None]]


@dataclass
class Identity:
    user_id: str
    tenant_id: str
    role: str
    token: str = field(repr=False)
    namespace: str = "default"


@dataclass
class RequestContext:
    request_id: UUID
    conversation_id: UUID
    identity: Identity
    cfg: AgentConfig
    user_text: str
    emit: Emit
    started: float = field(default_factory=time.monotonic)
    deadline: float = 0.0

    llm_calls: int = 0
    llm_retries: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_estimated: bool = False
    usage_unknown: bool = False
    cost_usd: float = 0.0
    tool_seq: int = 0
    llm_seq: int = 0
    first_text_at: float | None = None
    tool_cache: dict[str, Any] = field(default_factory=dict)
    tool_repeats: dict[str, int] = field(default_factory=dict)
    account: dict | None = None
    sources_used: list[dict] = field(default_factory=list)
    retrieved_docs: list[str] = field(default_factory=list)
    proposals: list[str] = field(default_factory=list)
    answer_parts: list[str] = field(default_factory=list)
    attempt_text: list[str] = field(default_factory=list)

    def partial_text(self) -> str:
        return "".join(self.answer_parts) + "".join(self.attempt_text)

    @property
    def namespace(self) -> str:
        return self.identity.namespace

    def remaining(self) -> float:
        return self.deadline - time.monotonic()


class BudgetExceeded(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason
        self.message = message
