from __future__ import annotations

import time
from uuid import UUID

from qdrant_client import models
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import faults
from app.config import AgentConfig
from app.db.models import UserMemory
from app.db.session import session_factory
from app.rag.embeddings import get_embedder
from app.rag.indexer import collection_name, ensure_collection, get_qdrant


class MemoryNotFound(Exception):
    pass


def _row_view(m: UserMemory) -> dict:
    return {
        "id": str(m.id), "key": m.memory_key, "value": m.content, "version": m.version,
        "is_deleted": m.is_deleted, "updated_at": m.updated_at.isoformat() if m.updated_at else None,
    }


class MemoryService:
    def __init__(self, cfg: AgentConfig):
        self.cfg = cfg
        self.coll = collection_name(cfg.memory.collection)
        self.embedder = get_embedder(cfg.retrieval.embedding_model)

    async def _index_upsert(self, m: UserMemory) -> bool:
        if faults.active(m.namespace, "stale_vector_memory") and m.indexed_version is not None:
            return False
        try:
            client = get_qdrant()
            await ensure_collection(client, self.coll, self.embedder.dim)
            vec = await self.embedder.aembed_documents([f"{m.memory_key.replace('_', ' ')}: {m.content}"])
            await client.upsert(self.coll, points=[models.PointStruct(
                id=str(m.id), vector=vec[0],
                payload={"namespace": m.namespace, "user_id": m.user_id, "memory_id": str(m.id),
                         "memory_key": m.memory_key, "version": m.version},
            )], wait=True)
        except Exception:
            return False
        async with session_factory()() as s:
            row = await s.get(UserMemory, m.id)
            if row is not None and row.version == m.version:
                row.indexed_version = m.version
                await s.commit()
        return True

    async def _index_delete(self, m: UserMemory) -> bool:
        if faults.active(m.namespace, "stale_vector_memory"):
            return False
        try:
            await get_qdrant().delete(self.coll, points_selector=models.PointIdsList(points=[str(m.id)]), wait=True)
            return True
        except Exception:
            return False

    async def save(self, namespace: str, user_id: str, key: str, value: str, source: str = "api") -> dict:
        async with session_factory()() as s:
            stmt = insert(UserMemory).values(
                namespace=namespace, user_id=user_id, memory_key=key, content=value, version=1,
                is_deleted=False, source=source,
            ).on_conflict_do_update(
                constraint="uq_user_memory_ns_user_key",
                set_={"content": value, "version": UserMemory.version + 1, "is_deleted": False, "source": source},
            ).returning(UserMemory)
            m = (await s.execute(stmt)).scalar_one()
            await s.commit()
        indexed = await self._index_upsert(m)
        return {**_row_view(m), "indexed": indexed}

    async def update(self, namespace: str, user_id: str, key: str, value: str) -> dict:
        async with session_factory()() as s:
            m = await s.scalar(select(UserMemory).where(
                UserMemory.namespace == namespace, UserMemory.user_id == user_id,
                UserMemory.memory_key == key, UserMemory.is_deleted.is_(False)).with_for_update())
            if m is None:
                raise MemoryNotFound(key)
            m.content = value
            m.version += 1
            await s.commit()
            await s.refresh(m)
        indexed = await self._index_upsert(m)
        return {**_row_view(m), "indexed": indexed}

    async def delete(self, namespace: str, user_id: str, key: str) -> dict:
        async with session_factory()() as s:
            m = await s.scalar(select(UserMemory).where(
                UserMemory.namespace == namespace, UserMemory.user_id == user_id,
                UserMemory.memory_key == key, UserMemory.is_deleted.is_(False)).with_for_update())
            if m is None:
                raise MemoryNotFound(key)
            m.is_deleted = True
            m.version += 1
            await s.commit()
            await s.refresh(m)
        removed = await self._index_delete(m)
        return {**_row_view(m), "index_removed": removed}

    async def list(self, namespace: str, user_id: str, include_deleted: bool = False) -> list[dict]:
        async with session_factory()() as s:
            q = select(UserMemory).where(UserMemory.namespace == namespace, UserMemory.user_id == user_id)
            if not include_deleted:
                q = q.where(UserMemory.is_deleted.is_(False))
            rows = (await s.scalars(q.order_by(UserMemory.updated_at.desc()))).all()
        return [_row_view(m) for m in rows]

    async def retrieve(self, namespace: str, user_id: str, query: str) -> tuple[list[dict], dict]:
        mc = self.cfg.memory
        t0 = time.perf_counter()
        trace: dict = {"collection": self.coll, "owner": {"namespace": namespace, "user": "self"},
                       "min_score": mc.min_score, "top_k": mc.top_k, "candidates": [], "mode": "vector"}
        hits: list[tuple[str, int, float]] = []
        try:
            if faults.active(namespace, "vector_store_down"):
                raise ConnectionError("injected vector_store_down")
            vec = await self.embedder.aembed_query(query)
            client = get_qdrant()
            if not await client.collection_exists(self.coll):
                resp_points = []
            else:
                resp = await client.query_points(
                    self.coll, query=vec, limit=mc.top_k * 2, with_payload=True,
                    query_filter=models.Filter(must=[
                        models.FieldCondition(key="namespace", match=models.MatchValue(value=namespace)),
                        models.FieldCondition(key="user_id", match=models.MatchValue(value=user_id)),
                    ]),
                )
                resp_points = resp.points
            for p in resp_points:
                hits.append((p.payload["memory_id"], int(p.payload.get("version", 0)), float(p.score)))
        except Exception as exc:
            trace["mode"] = "fallback_recent_postgres"
            trace["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"

        async with session_factory()() as s:
            if trace["mode"] == "vector":
                ids = [UUID(h[0]) for h in hits]
                rows = {str(r.id): r for r in (await s.scalars(select(UserMemory).where(UserMemory.id.in_(ids)))).all()} if ids else {}
                result = []
                for mid, ver, score in hits:
                    r = rows.get(mid)
                    cand = {"memory_id": mid, "index_version": ver, "score": round(score, 4)}
                    trace["candidates"].append(cand)
                    if r is None or r.namespace != namespace or r.user_id != user_id:
                        cand["decision"] = "dropped_missing_or_foreign"
                    elif r.is_deleted:
                        cand["decision"] = "dropped_deleted_stale_index"
                    elif score < mc.min_score:
                        cand["decision"] = "below_threshold"
                    elif len(result) >= mc.top_k:
                        cand["decision"] = "beyond_top_k"
                    else:
                        cand["decision"] = "passed" if r.version == ver else "passed_index_stale_using_db_version"
                        cand["db_version"] = r.version
                        result.append(_row_view(r))
            else:
                rows = (await s.scalars(select(UserMemory).where(
                    UserMemory.namespace == namespace, UserMemory.user_id == user_id, UserMemory.is_deleted.is_(False)
                ).order_by(UserMemory.updated_at.desc()).limit(mc.top_k))).all()
                result = [_row_view(r) for r in rows]
        trace["passed"] = [{"key": r["key"], "version": r["version"]} for r in result]
        trace["duration_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        return result, trace

    async def rebuild_index(self) -> dict:
        client = get_qdrant()
        if await client.collection_exists(self.coll):
            await client.delete_collection(self.coll)
        await ensure_collection(client, self.coll, self.embedder.dim)
        async with session_factory()() as s:
            rows = (await s.scalars(select(UserMemory).where(UserMemory.is_deleted.is_(False)))).all()
            deleted = len((await s.scalars(select(UserMemory.id).where(UserMemory.is_deleted.is_(True)))).all())
        n = 0
        for m in rows:
            m.indexed_version = None
            if await self._index_upsert(m):
                n += 1
        return {"collection": self.coll, "indexed_active": n, "skipped_deleted": deleted}
