from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import select

from app.config import AgentConfig, get_settings
from app.db.models import KBDocument
from app.db.session import session_factory
from app.rag.embeddings import get_embedder

_qdrant: AsyncQdrantClient | None = None


def get_qdrant() -> AsyncQdrantClient:
    global _qdrant
    if _qdrant is None:
        _qdrant = AsyncQdrantClient(url=get_settings().qdrant_url, timeout=5)
    return _qdrant


def set_qdrant(client: AsyncQdrantClient | None) -> None:
    global _qdrant
    _qdrant = client


def collection_name(base: str) -> str:
    return f"{get_settings().collection_prefix}{base}"


def corpus_path() -> Path:
    return get_settings().data_dir / "knowledge.jsonl"


def corpus_fingerprint(path: Path | None = None) -> str:
    path = path or corpus_path()
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except FileNotFoundError:
        return "missing"


def load_corpus(path: Path | None = None) -> list[dict]:
    path = path or corpus_path()
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


_SENT = re.compile(r"(?<=[.!?])\s+")


def chunk_text(text: str, max_chars: int, overlap_sentences: int = 1) -> list[str]:
    sentences = [s for s in _SENT.split(text.strip()) if s]
    if not sentences:
        return []
    chunks: list[list[str]] = []
    cur: list[str] = []
    for s in sentences:
        if cur and len(" ".join(cur + [s])) > max_chars:
            chunks.append(cur)
            cur = cur[-overlap_sentences:] if overlap_sentences else []
            if cur and len(" ".join(cur + [s])) > max_chars:
                cur = []
        cur.append(s)
    if cur and (not chunks or cur != chunks[-1][-len(cur):]):
        chunks.append(cur)
    return [" ".join(c) for c in chunks]


def compute_index_version(cfg: AgentConfig, corpus_fp: str) -> str:
    r = cfg.retrieval
    raw = f"{corpus_fp}|{r.embedding_model}|{r.chunk_max_chars}|{r.chunk_overlap_sentences}"
    return "kb-" + hashlib.sha256(raw.encode()).hexdigest()[:10]


def _doc_hash(doc: dict) -> str:
    keys = ("title", "text", "scope", "tenant_id", "status", "source_kind")
    return hashlib.sha256(json.dumps({k: doc.get(k) for k in keys}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def active_versions(docs: list[dict]) -> dict[str, int]:
    active: dict[str, int] = {}
    for d in docs:
        if d["status"] == "current":
            active[d["document_id"]] = max(active.get(d["document_id"], 0), d["version"])
    return active


async def ensure_collection(client: AsyncQdrantClient, name: str, dim: int) -> None:
    if not await client.collection_exists(name):
        await client.create_collection(name, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE))
    for field, schema in (
        ("is_active", models.PayloadSchemaType.BOOL),
        ("scope", models.PayloadSchemaType.KEYWORD),
        ("tenant_id", models.PayloadSchemaType.KEYWORD),
        ("document_id", models.PayloadSchemaType.KEYWORD),
        ("namespace", models.PayloadSchemaType.KEYWORD),
        ("user_id", models.PayloadSchemaType.KEYWORD),
    ):
        try:
            await client.create_payload_index(name, field_name=field, field_schema=schema)
        except Exception:
            pass


async def index_corpus(cfg: AgentConfig, docs: list[dict] | None = None, corpus_fp: str | None = None,
                       collection: str | None = None) -> dict:
    docs = docs if docs is not None else load_corpus()
    corpus_fp = corpus_fp or corpus_fingerprint()
    coll = collection or collection_name(cfg.retrieval.collection)
    index_version = compute_index_version(cfg, corpus_fp)
    embedder = get_embedder(cfg.retrieval.embedding_model)
    client = get_qdrant()
    await ensure_collection(client, coll, embedder.dim)

    active = active_versions(docs)
    stats = {"collection": coll, "index_version": index_version, "documents": len(docs),
             "indexed": 0, "skipped_unchanged": 0, "chunks_written": 0, "activated": 0, "deactivated": 0}

    async with session_factory()() as session:
        rows = (await session.scalars(select(KBDocument).where(KBDocument.collection == coll))).all()
        registry = {(r.document_id, r.version): r for r in rows}

        for doc in docs:
            key = (doc["document_id"], doc["version"])
            h = _doc_hash(doc)
            is_active = active.get(doc["document_id"]) == doc["version"]
            row = registry.get(key)
            if row is not None and row.content_hash == h:
                stats["skipped_unchanged"] += 1
                continue
            await client.delete(coll, points_selector=models.FilterSelector(filter=models.Filter(must=[
                models.FieldCondition(key="document_id", match=models.MatchValue(value=doc["document_id"])),
                models.FieldCondition(key="version", match=models.MatchValue(value=doc["version"])),
            ])), wait=True)
            chunks = chunk_text(doc["text"], cfg.retrieval.chunk_max_chars, cfg.retrieval.chunk_overlap_sentences)
            vectors = await embedder.aembed_documents([f"{doc['title']}. {c}" for c in chunks])
            points = []
            for i, (chunk, vec) in enumerate(zip(chunks, vectors)):
                chunk_id = f"{doc['document_id']}:v{doc['version']}:c{i}"
                points.append(models.PointStruct(
                    id=str(uuid5(NAMESPACE_URL, chunk_id)),
                    vector=vec,
                    payload={
                        "document_id": doc["document_id"], "version": doc["version"], "chunk_id": chunk_id,
                        "chunk_no": i, "title": doc["title"], "text": chunk, "status": doc["status"],
                        "is_active": is_active, "scope": doc["scope"], "tenant_id": doc.get("tenant_id"),
                        "source_kind": doc.get("source_kind", "manual"), "content_hash": h,
                        "index_version": index_version,
                        "source_ref": {"file": "knowledge.jsonl", "document_id": doc["document_id"],
                                       "version": doc["version"], "chunk_no": i},
                    },
                ))
            await client.upsert(coll, points=points, wait=True)
            stats["indexed"] += 1
            stats["chunks_written"] += len(points)
            if row is None:
                row = KBDocument(collection=coll, document_id=doc["document_id"], version=doc["version"])
                session.add(row)
                registry[key] = row
                if is_active:
                    stats["activated"] += 1
            elif row.is_active != is_active:
                stats["activated" if is_active else "deactivated"] += 1
            row.content_hash, row.status, row.scope = h, doc["status"], doc["scope"]
            row.tenant_id, row.source_kind, row.chunks = doc.get("tenant_id"), doc.get("source_kind", "manual"), len(points)
            row.is_active, row.index_version = is_active, index_version

        present = {(d["document_id"], d["version"]) for d in docs}
        for key, row in registry.items():
            should = key in present and active.get(key[0]) == key[1]
            if row.is_active != should or row.index_version != index_version:
                if row.is_active != should:
                    stats["activated" if should else "deactivated"] += 1
                await client.set_payload(coll, payload={"is_active": should, "index_version": index_version},
                                         points=models.Filter(must=[
                                             models.FieldCondition(key="document_id", match=models.MatchValue(value=key[0])),
                                             models.FieldCondition(key="version", match=models.MatchValue(value=key[1])),
                                         ]), wait=True)
                row.is_active, row.index_version = should, index_version
        await session.commit()

    info = await client.get_collection(coll)
    stats["points_total"] = info.points_count
    stats["active_documents"] = len(active)
    _INDEX_VERSION_CACHE[coll] = index_version
    return stats


_INDEX_VERSION_CACHE: dict[str, str] = {}


async def current_index_version(coll: str) -> str | None:
    if coll in _INDEX_VERSION_CACHE:
        return _INDEX_VERSION_CACHE[coll]
    async with session_factory()() as session:
        row = await session.scalar(
            select(KBDocument.index_version).where(KBDocument.collection == coll).order_by(KBDocument.indexed_at.desc()).limit(1)
        )
    if row:
        _INDEX_VERSION_CACHE[coll] = row
    return row
