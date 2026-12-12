from __future__ import annotations

import argparse
import asyncio
import copy
import json

from qdrant_client import models
from sqlalchemy import delete

from app.config import get_agent_config
from app.db.models import KBDocument
from app.db.session import session_factory
from app.rag.indexer import corpus_fingerprint, get_qdrant, index_corpus, load_corpus
from app.agent.state import Identity
from app.rag.search import search_knowledge

DEMO = "demo_kb_update"
WHO = Identity(user_id="alice", tenant_id="borealis", role="user", token="")


async def reset() -> None:
    client = get_qdrant()
    if await client.collection_exists(DEMO):
        await client.delete_collection(DEMO)
    async with session_factory()() as s:
        await s.execute(delete(KBDocument).where(KBDocument.collection == DEMO))
        await s.commit()


async def versions_in_store(doc_id: str) -> list[dict]:
    pts, _ = await get_qdrant().scroll(DEMO, limit=50, with_payload=True, scroll_filter=models.Filter(must=[
        models.FieldCondition(key="document_id", match=models.MatchValue(value=doc_id))]))
    return sorted(({"chunk_id": p.payload["chunk_id"], "is_active": p.payload["is_active"]} for p in pts),
                  key=lambda x: x["chunk_id"])


async def ask(cfg, q: str) -> dict:
    out = await search_knowledge(q, WHO, cfg)
    return {"query": q, "passed": [h["source"] for h in out.hits],
            "candidates": [(c["document_id"], c.get("version"), c["decision"]) for c in out.candidates[:6]]}


def show(title: str, obj) -> None:
    print(f"\n== {title}\n{json.dumps(obj, ensure_ascii=False, indent=1)}")


async def main(keep: bool) -> None:
    cfg = copy.deepcopy(get_agent_config())
    cfg.retrieval.collection = DEMO
    await reset()
    docs = load_corpus()
    fp = corpus_fingerprint()

    show("1. initial indexing of the corpus copy", await index_corpus(cfg, docs, fp, DEMO))
    show("2. same corpus again (expect indexed=0, points_total unchanged)", await index_corpus(cfg, docs, fp, DEMO))
    show("sso before update", {"store": await versions_in_store("sso"),
                               "search": await ask(cfg, "Доступен ли SAML SSO на тарифе Team?")})

    v2 = docs + [{
        "document_id": "sso", "version": 2, "title": "Единый вход",
        "text": "С обновления 2026 года SAML SSO доступен на тарифах Team и Business. Настройку выполняет "
                "администратор организации. На Starter доступен только вход по электронной почте.",
        "scope": "public", "tenant_id": None, "status": "current", "source_kind": "manual"}]
    for d in v2:
        if d["document_id"] == "sso" and d["version"] == 1:
            d["status"] = "obsolete"
    show("3. sso v2 published, v1 marked obsolete (expect indexed=2: v2 new + v1 status, others skipped)",
         await index_corpus(cfg, v2, fp + "-sso-v2", DEMO))
    show("sso after update", {"store": await versions_in_store("sso"),
                              "search": await ask(cfg, "Доступен ли SAML SSO на тарифе Team?")})

    removed = [d for d in v2 if d["document_id"] != "linux_client"]
    show("4. linux_client removed from the corpus (expect deactivated=1)",
         await index_corpus(cfg, removed, fp + "-sso-v2-nolinux", DEMO))
    show("linux_client after removal", {"store": await versions_in_store("linux_client"),
                                        "search": await ask(cfg, "Есть ли настольный клиент NimbusDesk для Linux?")})
    if not keep:
        await reset()
        print(f"\ndemo collection {DEMO} and its registry rows removed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    asyncio.run(main(ap.parse_args().keep))
