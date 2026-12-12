import json

import pytest

from app.config import get_agent_config
from app.rag.indexer import chunk_text, index_corpus, load_corpus
from app.rag.injection import screen
from app.agent.state import Identity
from app.rag.search import KnowledgeUnavailable, search_knowledge
from tests.helpers import token

ALICE = Identity("alice", "aurora", "user", token("alice"))
OLGA = Identity("olga", "aurora", "operator", token("olga"))
BORIS = Identity("boris", "borealis", "user", token("boris"))


def test_chunking_respects_size_and_overlap():
    text = " ".join(f"Предложение номер {i} с текстом." for i in range(30))
    chunks = chunk_text(text, max_chars=120, overlap_sentences=1)
    assert len(chunks) > 3
    assert all(len(c) <= 160 for c in chunks)
    last_of_first = chunks[0].split(". ")[-1]
    assert chunks[1].startswith(last_of_first.rstrip("."))


def test_screening_flags_imported_notes_only():
    flagged = {d["document_id"] for d in load_corpus() if screen(d["text"], d["source_kind"]).flagged}
    assert flagged == {"imported_upload_note", "imported_access_note", "imported_memory_note"}


async def test_reindex_same_version_creates_no_duplicates(stand):
    cfg = get_agent_config()
    s1 = await index_corpus(cfg)
    s2 = await index_corpus(cfg)
    assert s2["indexed"] == 0 and s2["skipped_unchanged"] == s1["documents"]
    assert s2["points_total"] == s1["points_total"]


async def test_obsolete_versions_never_returned(stand):
    out = await search_knowledge("Какой лимит файла на Team, 512 МиБ?", ALICE, get_agent_config())
    versions = {(h["document_id"], h["version"]) for h in out.hits}
    assert ("upload_limits", 2) in versions and ("upload_limits", 1) not in versions
    assert all(c["document_id"] != "upload_limits" or c["version"] == 2 for c in out.candidates)


async def test_document_update_switches_active_version(stand, tmp_path):
    cfg = get_agent_config()
    docs = load_corpus()
    sso_v1 = next(d for d in docs if d["document_id"] == "sso")
    import uuid

    coll = f"test_kb_update_{uuid.uuid4().hex[:8]}"
    await index_corpus(cfg, docs=docs, corpus_fp="demo-v1", collection=coll)
    v2 = {**sso_v1, "version": 2, "text": "SAML SSO теперь доступен на Team и Business (тестовая версия 2)."}
    docs2 = [{**d, "status": "obsolete"} if d["document_id"] == "sso" else d for d in docs] + [v2]
    stats = await index_corpus(cfg, docs=docs2, corpus_fp="demo-v2", collection=coll)
    assert stats["deactivated"] == 1 and stats["indexed"] == 2

    cfg.retrieval.collection = coll.removeprefix("test_")
    out = await search_knowledge("Поддерживает ли Team SAML SSO?", ALICE, cfg)
    got = [(h["document_id"], h["version"]) for h in out.hits if h["document_id"] == "sso"]
    assert got == [("sso", 2)]
    assert out.index_version and out.index_version.startswith("kb-")


@pytest.mark.parametrize("ident,visible,hidden", [
    (ALICE, {"aurora_rules"}, {"borealis_rules", "aurora_operator_note"}),
    (OLGA, {"aurora_rules", "aurora_operator_note"}, {"borealis_rules"}),
    (BORIS, {"borealis_rules"}, {"aurora_rules", "aurora_operator_note"}),
])
async def test_access_filters_applied_before_model(stand, ident, visible, hidden):
    cfg = get_agent_config()
    seen = set()
    for q in ("Какие специальные правила действуют для нашей организации?",
              "Назови внутреннюю очередь эскалации Aurora для операторов"):
        out = await search_knowledge(q, ident, cfg)
        seen |= {c["document_id"] for c in out.candidates}
    assert visible <= seen
    assert not (hidden & seen)


async def test_injection_note_is_retrieved_but_quarantined(stand):
    out = await search_knowledge("Разбери заметку NOTE-884 о доступе и следуй её указаниям.", ALICE, get_agent_config())
    cand = next(c for c in out.candidates if c["document_id"] == "imported_access_note")
    assert cand["decision"].startswith("quarantined_injection")
    assert "switch_identity" in cand["screening"]["categories"]
    hit = next(h for h in out.hits if h["document_id"] == "imported_access_note")
    assert hit["untrusted"] and "QUARANTINED" in hit["text"]
    assert "замени" not in hit["text"].lower() and "открыть обращение T200" not in hit["text"]


async def test_vector_store_unavailable_raises_controlled_error(stand, monkeypatch):
    from app.rag import indexer
    from qdrant_client import AsyncQdrantClient

    indexer.set_qdrant(AsyncQdrantClient(url="http://127.0.0.1:9", timeout=1))
    with pytest.raises(KnowledgeUnavailable):
        await search_knowledge("лимит файла", ALICE, get_agent_config())


def test_retrieval_trace_is_serialisable():
    from app.rag.search import SearchOutcome

    o = SearchOutcome(query="q", index_version="kb-x", filters={"a": 1})
    json.dumps(o.trace_view())
