from __future__ import annotations

import asyncio
import os
import secrets
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest

from tests import stand_config

ROOT = Path(__file__).resolve().parents[1]

TOKENS = {"alice": "tok-alice-test", "anton": "tok-anton-test", "olga": "tok-olga-test", "boris": "tok-boris-test"}
ADMIN = "admin-test-token"
GRANT_SECRET = secrets.token_urlsafe(48)

os.environ.update({
    "AGENT_CONFIG": "mock",
    "ADMIN_TOKEN": ADMIN,
    "TEST_MODE": "true",
    "USER_TOKENS": ",".join(f"{u}:{t}" for u, t in TOKENS.items()),
    "TICKET_GRANT_SECRET": GRANT_SECRET,
    "OTEL_EXPORTER_OTLP_ENDPOINT": "",
    "HF_HUB_OFFLINE": os.environ.get("HF_HUB_OFFLINE", "1"),
    "TOKENIZERS_PARALLELISM": "false",
})
os.environ.pop("GROQ_API_KEY", None)

STAND: stand_config.StandConfig | None = None
OBSERVED: dict[str, str] = {}


def pytest_configure(config):
    global STAND
    try:
        STAND = stand_config.resolve(os.environ, stand_config.read_dotenv(ROOT / ".env"))
    except stand_config.StandConfigError as exc:
        raise pytest.UsageError(f"unsafe test stand configuration: {exc}") from None
    os.environ.update({"DATABASE_URL": STAND.database_url, "QDRANT_URL": STAND.qdrant_url,
                       "COLLECTION_PREFIX": STAND.collection_prefix})


def pytest_report_header(config):
    return f"test stand: {STAND.describe()}" if STAND else None


def pytest_terminal_summary(terminalreporter):
    if STAND is not None:
        terminalreporter.write_line(f"test stand (configured): {STAND.describe()}")
    if OBSERVED:
        terminalreporter.write_line("test stand (observed): " + " ".join(f"{k}={v}" for k, v in OBSERVED.items()))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(url: str, timeout: float = 90) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"{url} did not start")


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def _ensure_db() -> None:
    import asyncpg

    assert STAND is not None
    for kind, host, port in (("Postgres", STAND.pg_host, STAND.pg_port), ("Qdrant", STAND.qdrant_host, STAND.qdrant_port)):
        if not _reachable(host, port):
            raise RuntimeError(f"{kind} for tests is not reachable at {host}:{port}; start this project's stand"
                               f" (`make up`) or set TEST_DATABASE_URL / TEST_QDRANT_URL")

    async def go():
        conn = await asyncpg.connect(STAND.maintenance_dsn())
        try:
            if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname=$1", stand_config.TEST_DB_NAME):
                await conn.execute(f'CREATE DATABASE "{stand_config.TEST_DB_NAME}"')
        finally:
            await conn.close()
        conn = await asyncpg.connect(STAND.database_url.replace("postgresql+asyncpg", "postgresql", 1))
        try:
            OBSERVED["postgres"] = f"{STAND.pg_host}:{STAND.pg_port}"
            OBSERVED["current_database"] = await conn.fetchval("SELECT current_database()")
        finally:
            await conn.close()
        if OBSERVED["current_database"] != stand_config.TEST_DB_NAME:
            raise RuntimeError(f"connected to database {OBSERVED['current_database']!r}, expected the test database")

    asyncio.run(go())
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, check=True,
                   env={**os.environ}, capture_output=True)


def _observe_qdrant() -> None:
    assert STAND is not None
    r = httpx.get(f"{STAND.qdrant_url}/collections", timeout=5)
    r.raise_for_status()
    names = sorted(c["name"] for c in r.json()["result"]["collections"])
    OBSERVED["qdrant"] = f"{STAND.qdrant_host}:{STAND.qdrant_port}"
    OBSERVED["qdrant_test_collections"] = ",".join(n for n in names if n.startswith(STAND.collection_prefix)) or "-"


class Proc:
    def __init__(self, args: list[str], port: int, env: dict, health: str):
        self.args, self.port, self.env, self.health = args, port, env, health
        self.p: subprocess.Popen | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        self.p = subprocess.Popen(self.args + ["--port", str(self.port)], cwd=ROOT, env=self.env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait(self.url + self.health)

    def stop(self) -> None:
        if self.p:
            self.p.terminate()
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                self.p.kill()
            self.p = None

    def restart(self) -> None:
        self.stop()
        self.start()


@pytest.fixture(scope="session")
def stand(tmp_path_factory):
    _ensure_db()
    state_dir = tmp_path_factory.mktemp("external_state")
    ext_port = _free_port()
    ext = Proc([sys.executable, "-m", "uvicorn", "external_service.main:app", "--host", "127.0.0.1"], ext_port,
               {**os.environ, "STATE_DIR": str(state_dir), "LOST_RESPONSE_WAIT_S": "10"}, "/health")
    ext.start()
    os.environ["EXTERNAL_SERVICE_URL"] = ext.url
    app_proc = Proc([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1"], _free_port(),
                    {**os.environ}, "/health/live")
    subprocess.run([sys.executable, "-m", "scripts.seed", "--kb-only"], cwd=ROOT, check=True, env={**os.environ},
                   capture_output=True)
    app_proc.start()
    _observe_qdrant()
    yield {"external": ext, "app": app_proc}
    app_proc.stop()
    ext.stop()


@pytest.fixture
def ns() -> str:
    return "t-" + uuid.uuid4().hex[:12]


def auth(user: str, namespace: str) -> dict:
    return {"Authorization": f"Bearer {TOKENS[user]}", "X-Namespace": namespace}


@pytest.fixture(scope="session")
def admin_headers() -> dict:
    return {"X-Admin-Token": ADMIN}


@pytest.fixture(autouse=True)
async def _reset_singletons():
    from app.config import get_settings, set_agent_config
    from app.services import external_api

    get_settings.cache_clear()
    set_agent_config(None)
    external_api.set_external_client(None)
    yield
    from app.db.session import dispose_engine
    from app.rag import indexer

    client = external_api._client
    if client is not None:
        await client.aclose()
    external_api.set_external_client(None)
    await dispose_engine()
    if indexer._qdrant is not None:
        await indexer._qdrant.close()
    indexer.set_qdrant(None)
