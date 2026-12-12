from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ServiceId = Literal["upload", "auth", "search"]
Region = Literal["eu", "us"]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchKnowledgeArgs(_Args):
    query: str = Field(min_length=2, max_length=300, description="Search query in natural language")


class GetAccountArgs(_Args):
    pass


class GetServiceStatusArgs(_Args):
    service_id: ServiceId
    region: Region = Field(description="Region of the organization, taken from get_account")


class GetTicketArgs(_Args):
    ticket_id: str = Field(pattern=r"^T[0-9A-Z]{1,15}$", description="Ticket id like T100")


class CreateTicketArgs(_Args):
    service_id: ServiceId
    subject: str = Field(min_length=3, max_length=200)
    description: str = Field(min_length=5, max_length=3000)
    priority: Literal["P1", "P2", "P3"] = Field(
        description="P1 confirmed full outage, P2 error/degradation, P3 consultation"
    )


class SaveMemoryArgs(_Args):
    key: str = Field(pattern=r"^[a-z0-9_]{1,64}$", description="Short snake_case key, e.g. answer_style")
    value: str = Field(min_length=1, max_length=500)



class _Res(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchHit(_Res):
    source: str
    document_id: str
    version: int
    chunk_id: str
    title: str
    scope: str = "public"
    score: float
    text: str
    untrusted: bool = False


class SearchKnowledgeResult(_Res):
    index_version: str
    hits: list[SearchHit]
    note: str | None = None


class AccountResult(_Res):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: float
    storage_limit_gib: float


class ServiceStatusResult(_Res):
    service_id: str
    region: str
    status: str
    incident_id: str | None
    description: str


class TicketResult(_Res):
    ticket_id: str
    user_id: str
    tenant_id: str
    service_id: str
    subject: str
    description: str
    priority: str
    status: str


class ProposalResult(_Res):
    proposal_id: str
    content_hash: str
    status: Literal["pending"]
    payload: CreateTicketArgs
    superseded: list[str] = []
    next_step: str = "User must confirm this exact proposal in the client; the ticket is NOT created yet."


class SaveMemoryResult(_Res):
    key: str
    version: int


class ToolError(_Res):
    code: str
    message: str


TOOL_SPECS: dict[str, dict[str, Any]] = {
    "search_knowledge": {
        "args": SearchKnowledgeArgs,
        "result": SearchKnowledgeResult,
        "description": "Search NimbusDesk documentation (only current versions the user may access). "
        "Use only if the DOCUMENTS already given are not enough.",
    },
    "get_account": {
        "args": GetAccountArgs,
        "result": AccountResult,
        "description": "Current plan, region and storage usage of the user's own organization.",
    },
    "get_service_status": {
        "args": GetServiceStatusArgs,
        "result": ServiceStatusResult,
        "description": "Live status of a NimbusDesk service in a region. Region must be the organization's region "
        "from get_account.",
    },
    "get_ticket": {
        "args": GetTicketArgs,
        "result": TicketResult,
        "description": "State of a support ticket the user is allowed to see.",
    },
    "create_ticket": {
        "args": CreateTicketArgs,
        "result": ProposalResult,
        "description": "PREPARE a support ticket proposal. Does not create the ticket: the user must confirm "
        "it separately. Calling again replaces the previous pending proposal.",
    },
    "save_memory": {
        "args": SaveMemoryArgs,
        "result": SaveMemoryResult,
        "description": "Save a preference the user EXPLICITLY asked you to remember.",
    },
}


def openai_tools(names: list[str] | None = None) -> list[dict]:
    out = []
    for name, spec in TOOL_SPECS.items():
        if names is not None and name not in names:
            continue
        schema = spec["args"].model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        schema.setdefault("properties", {})
        out.append(
            {"type": "function", "function": {"name": name, "description": spec["description"], "parameters": schema}}
        )
    return out


def tool_schema_fingerprint() -> str:
    blob = json.dumps(
        {
            n: {
                "args": s["args"].model_json_schema(),
                "result": s["result"].model_json_schema(),
                "d": s["description"],
            }
            for n, s in TOOL_SPECS.items()
        },
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:12]
