from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

TEST_DB_NAME = "nimbusdesk_test"
COLLECTION_PREFIX = "test_"
DEFAULT_PG_PORT = 5433
DEFAULT_QDRANT_PORT = 6335
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
COMPOSE_PG = ("postgres", 5432)
COMPOSE_QDRANT = ("qdrant", 6333)
GENERIC_PORTS = {"postgres": 5432, "qdrant": 6333}
KEYS = ("TEST_DATABASE_URL", "TEST_QDRANT_URL", "TEST_ALLOWED_ENDPOINTS", "PG_PORT", "QDRANT_PORT",
        "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")


class StandConfigError(Exception):
    pass


@dataclass(frozen=True)
class StandConfig:
    database_url: str
    qdrant_url: str
    collection_prefix: str
    pg_host: str
    pg_port: int
    pg_database: str
    qdrant_host: str
    qdrant_port: int

    def maintenance_dsn(self) -> str:
        u = urlsplit(self.database_url)
        return f"postgresql://{u.netloc}/postgres"

    def describe(self) -> str:
        return (f"postgres={self.pg_host}:{self.pg_port}/{self.pg_database} "
                f"qdrant={self.qdrant_url} collection_prefix={self.collection_prefix}")


def read_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        if k.strip() in KEYS:
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _port(raw: str | None, default: int, name: str) -> int:
    if not raw:
        return default
    try:
        p = int(raw)
    except ValueError:
        raise StandConfigError(f"{name}={raw!r} is not a port number") from None
    if not 0 < p < 65536:
        raise StandConfigError(f"{name}={p} is out of range")
    return p


def _endpoints(raw: str | None) -> set[tuple[str, int]]:
    out: set[tuple[str, int]] = set()
    for part in filter(None, (p.strip() for p in (raw or "").split(","))):
        host, sep, port = part.rpartition(":")
        if not sep or not host:
            raise StandConfigError(f"TEST_ALLOWED_ENDPOINTS entry {part!r} must be host:port")
        out.add((host.strip("[]").lower(), _port(port, 0, "TEST_ALLOWED_ENDPOINTS port")))
    return out


def _allowed(kind: str, local_port: int, compose: tuple[str, int], extra: set[tuple[str, int]]) -> set[tuple[str, int]]:
    allowed = {compose} | extra
    if local_port != GENERIC_PORTS[kind]:
        allowed |= {(h, local_port) for h in LOOPBACK}
    return allowed


def _check_endpoint(kind: str, var: str, host: str, port: int, allowed: set[tuple[str, int]]) -> None:
    if (host, port) in allowed:
        return
    listed = ", ".join(f"{h}:{p}" for h, p in sorted(allowed))
    hint = ""
    if host in LOOPBACK and port == GENERIC_PORTS[kind]:
        hint = (f" Port {port} on this host is the generic {kind} port and may belong to another project;"
                f" this project's stand publishes {kind} on the port from "
                f"{'PG_PORT' if kind == 'postgres' else 'QDRANT_PORT'} (default "
                f"{DEFAULT_PG_PORT if kind == 'postgres' else DEFAULT_QDRANT_PORT}).")
    raise StandConfigError(
        f"{var} points to unexpected {kind} endpoint {host}:{port}. Allowed: {listed}.{hint}"
        f" If this endpoint is really the test stand, add it to TEST_ALLOWED_ENDPOINTS.")


def resolve(env: Mapping[str, str], dotenv: Mapping[str, str] | None = None) -> StandConfig:
    dotenv = dotenv or {}

    def get(key: str) -> str | None:
        return env.get(key) or dotenv.get(key) or None

    pg_local = _port(get("PG_PORT"), DEFAULT_PG_PORT, "PG_PORT")
    q_local = _port(get("QDRANT_PORT"), DEFAULT_QDRANT_PORT, "QDRANT_PORT")
    extra = _endpoints(get("TEST_ALLOWED_ENDPOINTS"))
    user = get("POSTGRES_USER") or "postgres"
    password = get("POSTGRES_PASSWORD") or "postgres"
    main_db = get("POSTGRES_DB") or "nimbusdesk"

    db_url = get("TEST_DATABASE_URL") or f"postgresql+asyncpg://{user}:{password}@127.0.0.1:{pg_local}/{TEST_DB_NAME}"
    u = urlsplit(db_url)
    if u.scheme != "postgresql+asyncpg":
        raise StandConfigError(f"TEST_DATABASE_URL must use postgresql+asyncpg://, got {u.scheme or 'no'} scheme")
    try:
        pg_host, pg_port = (u.hostname or "").lower(), u.port or 5432
    except ValueError:
        raise StandConfigError("TEST_DATABASE_URL has an invalid port") from None
    if not pg_host:
        raise StandConfigError("TEST_DATABASE_URL has no host")
    database = u.path.lstrip("/")
    if database == main_db:
        raise StandConfigError(f"TEST_DATABASE_URL points to the application's main database {main_db!r};"
                               f" tests must use {TEST_DB_NAME!r}")
    if database != TEST_DB_NAME:
        raise StandConfigError(f"TEST_DATABASE_URL must name the database {TEST_DB_NAME!r}, got {database or 'none'!r}")
    if u.query or u.fragment:
        raise StandConfigError("TEST_DATABASE_URL must not carry query parameters")
    _check_endpoint("postgres", "TEST_DATABASE_URL", pg_host, pg_port, _allowed("postgres", pg_local, COMPOSE_PG, extra))

    q_url = (get("TEST_QDRANT_URL") or f"http://127.0.0.1:{q_local}").rstrip("/")
    q = urlsplit(q_url)
    if q.scheme not in ("http", "https"):
        raise StandConfigError(f"TEST_QDRANT_URL must be http(s)://host:port, got {q.scheme or 'no'} scheme")
    try:
        q_host, q_port = (q.hostname or "").lower(), q.port or (443 if q.scheme == "https" else 6333)
    except ValueError:
        raise StandConfigError("TEST_QDRANT_URL has an invalid port") from None
    if not q_host:
        raise StandConfigError("TEST_QDRANT_URL has no host")
    if q.path not in ("", "/") or q.query:
        raise StandConfigError("TEST_QDRANT_URL must be just scheme://host:port")
    _check_endpoint("qdrant", "TEST_QDRANT_URL", q_host, q_port, _allowed("qdrant", q_local, COMPOSE_QDRANT, extra))

    return StandConfig(database_url=db_url, qdrant_url=q_url, collection_prefix=COLLECTION_PREFIX,
                       pg_host=pg_host, pg_port=pg_port, pg_database=database, qdrant_host=q_host, qdrant_port=q_port)
