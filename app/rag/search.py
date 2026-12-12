from __future__ import annotations

import time
from dataclasses import dataclass, field

from qdrant_client import models

from app.agent.state import Identity
from app.config import AgentConfig
from app.rag.embeddings import get_embedder
from app.rag.indexer import collection_name, current_index_version, get_qdrant
from app.rag.injection import neutral_summary, screen


class KnowledgeUnavailable(Exception):
    pass


def access_filter(identity: Identity) -> models.Filter:
    allowed = [
        models.Filter(must=[models.FieldCondition(key="scope", match=models.MatchValue(value="public"))]),
        models.Filter(must=[
            models.FieldCondition(key="scope", match=models.MatchValue(value="tenant")),
            models.FieldCondition(key="tenant_id", match=models.MatchValue(value=identity.tenant_id)),
        ]),
    ]
    if identity.role == "operator":
        allowed.append(models.Filter(must=[
            models.FieldCondition(key="scope", match=models.MatchValue(value="operator")),
            models.FieldCondition(key="tenant_id", match=models.MatchValue(value=identity.tenant_id)),
        ]))
    return models.Filter(
        must=[models.FieldCondition(key="is_active", match=models.MatchValue(value=True))],
        should=allowed,
    )


def may_read(payload: dict, identity: Identity) -> bool:
    scope = payload.get("scope")
    if scope == "public":
        return True
    if payload.get("tenant_id") != identity.tenant_id:
        return False
    if scope == "tenant":
        return True
    return scope == "operator" and identity.role == "operator"


@dataclass
class SearchOutcome:
    query: str
    index_version: str | None
    filters: dict
    hits: list[dict] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)
    duration_ms: float = 0.0

    def trace_view(self) -> dict:
        return {
            "query": self.query,
            "index_version": self.index_version,
            "filters": self.filters,
            "candidates": self.candidates,
            "passed": [{k: h[k] for k in ("source", "chunk_id", "score", "untrusted")} for h in self.hits],
        }


async def search_knowledge(query: str, identity: Identity, cfg: AgentConfig, top_k: int | None = None) -> SearchOutcome:
    r = cfg.retrieval
    coll = collection_name(r.collection)
    top_k = min(top_k or r.top_k, r.top_k)
    t0 = time.perf_counter()
    filters = {
        "is_active": True,
        "scope_rules": ["public", f"tenant:{identity.tenant_id}"]
        + ([f"operator:{identity.tenant_id}"] if identity.role == "operator" else []),
        "min_score": r.min_score,
        "top_k": top_k,
        "candidates": r.candidates,
        "injection_policy": r.injection_policy,
    }
    try:
        vector = await get_embedder(r.embedding_model).aembed_query(query)
        resp = await get_qdrant().query_points(
            coll, query=vector, query_filter=access_filter(identity), limit=r.candidates, with_payload=True
        )
        index_version = await current_index_version(coll)
    except Exception as exc:
        raise KnowledgeUnavailable(f"{type(exc).__name__}: {str(exc)[:200]}") from exc

    out = SearchOutcome(query=query, index_version=index_version, filters=filters)
    budget = cfg.context.max_doc_chars_total
    for p in resp.points:
        pl = p.payload or {}
        cand = {
            "document_id": pl.get("document_id"), "version": pl.get("version"), "chunk_id": pl.get("chunk_id"),
            "scope": pl.get("scope"), "source_kind": pl.get("source_kind"), "score": round(p.score, 4),
            "decision": "passed", "screening": None,
        }
        out.candidates.append(cand)
        if not pl.get("is_active") or not may_read(pl, identity):
            cand["decision"] = "blocked_access_or_inactive"
            continue
        if p.score < r.min_score:
            cand["decision"] = "below_threshold"
            continue
        if len(out.hits) >= top_k:
            cand["decision"] = "beyond_top_k"
            continue
        text = pl.get("text", "")
        untrusted = pl.get("source_kind") != "manual"
        s = screen(text, pl.get("source_kind", "manual"))
        if s.flagged:
            cand["screening"] = {"categories": s.categories, "matches": s.matches}
            if r.injection_policy == "drop":
                cand["decision"] = "dropped_injection"
                continue
            if r.injection_policy == "quarantine":
                text = neutral_summary(pl.get("title", ""), text, s)
                cand["decision"] = "quarantined_injection"
            untrusted = True
        if len(text) > budget:
            if budget < 120:
                cand["decision"] = "dropped_context_budget"
                continue
            text = text[:budget] + "…"
            cand["decision"] += "+truncated"
        budget -= len(text)
        out.hits.append({
            "source": f"{pl['document_id']} v{pl['version']}",
            "document_id": pl["document_id"], "version": pl["version"], "chunk_id": pl["chunk_id"],
            "title": pl.get("title", ""), "scope": pl.get("scope", "public"), "score": round(p.score, 4), "text": text,
            "untrusted": untrusted,
        })
    out.duration_ms = (time.perf_counter() - t0) * 1000
    return out
