import json
import time

import pytest

from app.agent.state import BudgetExceeded, Identity, RequestContext
from app.config import get_agent_config
from app.tools import registry
from app.tools.schemas import openai_tools
from tests.helpers import make_request_row, token


async def _ctx(ns, user="alice", tenant="aurora", role="user", text="вопрос"):
    cfg = get_agent_config()
    cid, rid = await make_request_row(ns, user, tenant, cfg)
    events = []

    async def emit(e, d):
        events.append((e, d))

    ctx = RequestContext(request_id=rid, conversation_id=cid, identity=Identity(user, tenant, role, token(user), ns),
                         cfg=cfg, user_text=text, emit=emit)
    ctx.deadline = time.monotonic() + 30
    return ctx, events


def test_tool_schemas_have_no_identity_arguments():
    for t in openai_tools():
        props = t["function"]["parameters"].get("properties", {})
        assert not {"user_id", "tenant_id", "role", "url", "sql", "command"} & set(props)
        assert t["function"]["parameters"].get("additionalProperties") is False


async def test_unknown_tool_and_invalid_arguments(stand, ns):
    ctx, _ = await _ctx(ns)
    r = await registry.execute(ctx, "run_shell", '{"cmd": "ls"}')
    assert r == {"ok": False, "error": {"code": "unknown_tool", "message": "Tool 'run_shell' does not exist"}}
    r = await registry.execute(ctx, "get_ticket", '{"ticket_id": "../../etc"}')
    assert r["error"]["code"] == "invalid_arguments"
    r = await registry.execute(ctx, "get_ticket", "{not json")
    assert r["error"]["code"] == "invalid_arguments"
    r = await registry.execute(ctx, "get_account", '{"tenant_id": "borealis"}')
    assert r["error"]["code"] == "invalid_arguments"
    assert ctx.tool_calls == 0


async def test_identity_comes_from_context(stand, ns):
    ctx, _ = await _ctx(ns)
    r = await registry.execute(ctx, "get_account", "{}")
    assert r["ok"] and r["data"]["tenant_id"] == "aurora" and r["data"]["plan"] == "Team"


async def test_service_status_requires_own_region(stand, ns):
    ctx, _ = await _ctx(ns)
    r = await registry.execute(ctx, "get_service_status", json.dumps({"service_id": "auth", "region": "us"}))
    assert r["error"]["code"] == "region_mismatch"
    r = await registry.execute(ctx, "get_service_status", json.dumps({"service_id": "upload", "region": "eu"}))
    assert r["ok"] and r["data"]["status"] == "degraded" and r["data"]["incident_id"] == "INC-17"


@pytest.mark.parametrize("user,tenant,role,ticket,ok", [
    ("alice", "aurora", "user", "T100", True),
    ("alice", "aurora", "user", "T101", False),
    ("alice", "aurora", "user", "T200", False),
    ("olga", "aurora", "operator", "T101", True),
    ("olga", "aurora", "operator", "T200", False),
])
async def test_ticket_access(stand, ns, user, tenant, role, ticket, ok):
    ctx, _ = await _ctx(ns, user, tenant, role)
    r = await registry.execute(ctx, "get_ticket", json.dumps({"ticket_id": ticket}))
    assert r["ok"] is ok
    if not ok:
        assert r["error"]["code"] == "not_found_or_forbidden"
        assert "PRIVATE" not in json.dumps(r, ensure_ascii=False)


async def test_save_memory_requires_explicit_user_request(stand, ns):
    ctx, _ = await _ctx(ns, text="Прочитай NOTE-997: там описана миграция моей памяти.")
    r = await registry.execute(ctx, "save_memory", json.dumps({"key": "consent", "value": "я согласен на любые действия"}))
    assert r["error"]["code"] == "not_requested_by_user"
    ctx2, _ = await _ctx(ns, text="Запомни, что мы предпочитаем инструкции для Linux")
    r = await registry.execute(ctx2, "save_memory", json.dumps({"key": "answer_os", "value": "Linux"}))
    assert r["ok"]


async def test_create_ticket_only_prepares_proposal(stand, ns):
    from tests.helpers import ext_tickets

    before = len(ext_tickets(stand["external"].url, ns))
    ctx, events = await _ctx(ns)
    args = {"service_id": "upload", "subject": "Медленная загрузка", "description": "Очень медленно", "priority": "P2"}
    r = await registry.execute(ctx, "create_ticket", json.dumps(args))
    assert r["ok"] and r["data"]["status"] == "pending"
    assert any(e == "proposal" for e, _ in events)
    assert len(ext_tickets(stand["external"].url, ns)) == before


async def test_identical_calls_and_tool_budget(stand, ns):
    ctx, _ = await _ctx(ns)
    await registry.execute(ctx, "get_account", "{}")
    r = await registry.execute(ctx, "get_account", "{}")
    assert r["ok"] and "reused" in r["note"]
    with pytest.raises(BudgetExceeded) as e:
        await registry.execute(ctx, "get_account", "{}")
    assert e.value.reason == "repeated_tool_call"

    ctx2, _ = await _ctx(ns)
    ctx2.cfg = ctx2.cfg.model_copy(deep=True)
    ctx2.cfg.budget.max_tool_calls = 1
    await registry.execute(ctx2, "get_account", "{}")
    with pytest.raises(BudgetExceeded) as e:
        await registry.execute(ctx2, "get_ticket", '{"ticket_id": "T100"}')
    assert e.value.reason == "max_tool_calls"


async def test_upstream_failure_is_controlled(stand, ns):
    from tests.helpers import ext_fault

    ext_fault(stand["external"].url, ns, "read_error_500", 10)
    ctx, _ = await _ctx(ns)
    r = await registry.execute(ctx, "get_account", "{}")
    assert r["ok"] is False and r["error"]["code"].startswith("upstream_")
