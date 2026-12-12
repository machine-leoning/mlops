from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.agent.orchestrator import orchestrator
from app.api.routes import admin, router, test_admin
from app.config import get_agent_config, get_settings
from app.db.session import dispose_engine, session_factory
from app.observability.tracing import init_tracing
from app.rag.indexer import collection_name, get_qdrant

log = logging.getLogger("nimbusdesk")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    cfg = get_agent_config()
    init_tracing(settings.otel_service_name, settings.otel_exporter_otlp_endpoint)
    recovered = await orchestrator.recover_after_restart()
    from app.rag.embeddings import get_embedder

    get_embedder(cfg.retrieval.embedding_model)
    log.warning("started config=%s version=%s recovered_running=%d", cfg.name, cfg.config_version, recovered)
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version=settings.app_version, lifespan=lifespan)
    app.include_router(router)
    app.include_router(admin)
    if settings.test_mode:
        app.include_router(test_admin)

    @app.get("/health/live")
    async def live():
        return {"status": "alive"}

    @app.get("/health")
    async def health():
        cfg = get_agent_config()
        checks: dict = {}

        async def timed(name, coro):
            t0 = time.perf_counter()
            try:
                checks[name] = {"ok": True, **(await coro)}
            except Exception as exc:
                checks[name] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:150]}"}
            checks[name]["ms"] = round((time.perf_counter() - t0) * 1000, 1)

        async def pg():
            async with session_factory()() as s:
                await s.execute(text("SELECT 1"))
                rev = (await s.execute(text("SELECT version_num FROM alembic_version"))).scalar()
            return {"migration": rev}

        async def qdrant():
            client = get_qdrant()
            coll = collection_name(cfg.retrieval.collection)
            exists = await client.collection_exists(coll)
            points = (await client.get_collection(coll)).points_count if exists else 0
            return {"kb_collection": coll, "kb_points": points}

        async def external():
            async with httpx.AsyncClient(timeout=3) as c:
                r = await c.get(f"{settings.external_service_url}/health")
                r.raise_for_status()
            return {}

        await timed("postgres", pg())
        await timed("qdrant", qdrant())
        await timed("domain_service", external())
        required_ok = all(c["ok"] for c in checks.values())
        return JSONResponse(
            {"status": "ok" if required_ok else "degraded", "checks": checks,
             "config": {"name": cfg.name, "version": cfg.config_version, "model": cfg.llm.model,
                        "prompt_version": cfg.prompt.version}},
            status_code=200 if required_ok else 503,
        )

    @app.get("/health/llm")
    async def health_llm():
        cfg = get_agent_config()
        if cfg.llm.provider == "mock":
            return {"ok": True, "provider": "mock", "model": cfg.llm.model, "paid": False}
        key = os.environ.get(cfg.llm.api_key_env)
        if not key:
            return JSONResponse({"ok": False, "error": f"{cfg.llm.api_key_env} not set"}, status_code=503)
        t0 = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(f"{cfg.llm.base_url.rstrip('/')}/models/{cfg.llm.model}",
                                headers={"Authorization": f"Bearer {key}"})
            ok = r.status_code == 200
            return JSONResponse({"ok": ok, "provider": cfg.llm.base_url, "model": cfg.llm.model,
                                 "status_code": r.status_code, "ms": round((time.perf_counter() - t0) * 1000, 1),
                                 "note": "metadata request only, no tokens spent"}, status_code=200 if ok else 503)
        except httpx.HTTPError as exc:
            return JSONResponse({"ok": False, "error": type(exc).__name__}, status_code=503)

    return app


app = create_app()
