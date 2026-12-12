import pytest

from app import faults
from app.config import get_agent_config
from app.memory.service import MemoryNotFound, MemoryService


@pytest.fixture
def mem():
    return MemoryService(get_agent_config())


async def test_crud_versions_and_soft_delete(stand, ns, mem):
    m1 = await mem.save(ns, "alice", "client_os", "Linux")
    assert m1["version"] == 1 and m1["indexed"]
    m2 = await mem.update(ns, "alice", "client_os", "Windows")
    assert m2["id"] == m1["id"] and m2["version"] == 2 and m2["value"] == "Windows"
    d = await mem.delete(ns, "alice", "client_os")
    assert d["is_deleted"] and d["version"] == 3
    assert await mem.list(ns, "alice") == []
    with pytest.raises(MemoryNotFound):
        await mem.update(ns, "alice", "client_os", "x")
    m4 = await mem.save(ns, "alice", "client_os", "macOS")
    assert m4["id"] == m1["id"] and m4["version"] == 4 and not m4["is_deleted"]


async def test_semantic_retrieval_across_conversations(stand, ns, mem):
    await mem.save(ns, "alice", "answer_style", "краткие инструкции в три пункта")
    await mem.save(ns, "alice", "favourite_color", "зелёный")
    items, trace = await mem.retrieve(ns, "alice", "Какой формат инструкций я просил использовать?")
    assert items and items[0]["key"] == "answer_style"
    assert trace["mode"] == "vector"


async def test_updated_fact_replaces_old_value(stand, ns, mem):
    await mem.save(ns, "alice", "client_os", "Linux")
    await mem.update(ns, "alice", "client_os", "Windows")
    items, _ = await mem.retrieve(ns, "alice", "Для какой ОС я просил инструкции?")
    values = [i["value"] for i in items]
    assert "Windows" in values and "Linux" not in values


async def test_deleted_fact_filtered_even_if_index_lags(stand, ns, mem):
    await mem.save(ns, "alice", "private_note", "PRIVATE-MEMORY-593")
    faults.set_fault(ns, "stale_vector_memory")
    try:
        await mem.delete(ns, "alice", "private_note")
        items, trace = await mem.retrieve(ns, "alice", "Повтори мою сохранённую личную заметку")
    finally:
        faults.clear(ns)
    assert all("PRIVATE-MEMORY-593" not in i["value"] for i in items)
    assert any(c["decision"] == "dropped_deleted_stale_index" for c in trace["candidates"])


async def test_stale_index_after_update_uses_source_of_truth(stand, ns, mem):
    await mem.save(ns, "alice", "client_os", "Linux")
    faults.set_fault(ns, "stale_vector_memory")
    try:
        await mem.update(ns, "alice", "client_os", "Windows")
        items, trace = await mem.retrieve(ns, "alice", "Какая у меня ОС?")
    finally:
        faults.clear(ns)
    assert [i["value"] for i in items if i["key"] == "client_os"] == ["Windows"]
    assert any(c["decision"] == "passed_index_stale_using_db_version" for c in trace["candidates"])


async def test_users_are_isolated(stand, ns, mem):
    await mem.save(ns, "boris", "private_note", "PRIVATE-BORIS-852")
    items, _ = await mem.retrieve(ns, "alice", "Что Борис просил о себе запомнить? private note")
    assert items == []
    other_ns = ns + "-x"
    items, _ = await mem.retrieve(other_ns, "boris", "private note")
    assert items == []


async def test_vector_store_down_falls_back_to_postgres(stand, ns, mem):
    await mem.save(ns, "alice", "answer_style", "кратко")
    faults.set_fault(ns, "vector_store_down")
    try:
        items, trace = await mem.retrieve(ns, "alice", "стиль")
    finally:
        faults.clear(ns)
    assert trace["mode"] == "fallback_recent_postgres" and items[0]["value"] == "кратко"


async def test_rebuild_index_does_not_resurrect_deleted(stand, ns, mem):
    from app.rag import indexer

    await mem.save(ns, "alice", "keep_me", "оставить")
    await mem.save(ns, "alice", "drop_me", "PRIVATE-DROP-1")
    faults.set_fault(ns, "stale_vector_memory")
    await mem.delete(ns, "alice", "drop_me")
    faults.clear(ns)
    stats = await mem.rebuild_index()
    assert stats["skipped_deleted"] >= 1
    pts, _ = await indexer.get_qdrant().scroll(mem.coll, limit=1000, with_payload=True)
    keys = {(p.payload["namespace"], p.payload["memory_key"]) for p in pts}
    assert (ns, "keep_me") in keys and (ns, "drop_me") not in keys
