from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tests import stand_config as sc
from tests.conftest import ROOT

PG = "postgresql+asyncpg://postgres:postgres@{}/{}"


def resolve(**env):
    return sc.resolve(env)


def test_defaults_are_this_projects_stand():
    cfg = resolve()
    assert (cfg.pg_host, cfg.pg_port, cfg.pg_database) == ("127.0.0.1", 5433, "nimbusdesk_test")
    assert (cfg.qdrant_host, cfg.qdrant_port) == ("127.0.0.1", 6335)
    assert cfg.qdrant_url == "http://127.0.0.1:6335" and cfg.collection_prefix == "test_"
    assert cfg.maintenance_dsn() == "postgresql://postgres:postgres@127.0.0.1:5433/postgres"


def test_defaults_follow_the_published_ports_and_credentials():
    cfg = resolve(PG_PORT="15433", QDRANT_PORT="16335", POSTGRES_USER="u", POSTGRES_PASSWORD="p")
    assert cfg.database_url == "postgresql+asyncpg://u:p@127.0.0.1:15433/nimbusdesk_test"
    assert cfg.qdrant_url == "http://127.0.0.1:16335"


def test_dotenv_is_used_after_environment(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("# c\nPG_PORT=15433\nQDRANT_PORT=16335\nDATABASE_URL=postgresql+asyncpg://x@h:1/nimbusdesk\n")
    dotenv = sc.read_dotenv(env_file)
    assert "DATABASE_URL" not in dotenv
    cfg = sc.resolve({"QDRANT_PORT": "26335"}, dotenv)
    assert cfg.pg_port == 15433 and cfg.qdrant_port == 26335
    assert sc.read_dotenv(tmp_path / "missing") == {}


@pytest.mark.parametrize("url", [
    PG.format("127.0.0.1:5433", "nimbusdesk_test"),
    PG.format("localhost:5433", "nimbusdesk_test"),
    PG.format("postgres:5432", "nimbusdesk_test"),
])
def test_accepted_database_urls(url):
    assert resolve(TEST_DATABASE_URL=url).pg_database == "nimbusdesk_test"


@pytest.mark.parametrize("url,fragment", [
    (PG.format("localhost:5432", "nimbusdesk_test"), "generic postgres port"),
    (PG.format("127.0.0.1:5432", "nimbusdesk_test"), "generic postgres port"),
    (PG.format("10.0.0.5:5433", "nimbusdesk_test"), "unexpected postgres endpoint 10.0.0.5:5433"),
    (PG.format("db.example.com:5432", "nimbusdesk_test"), "unexpected postgres endpoint"),
    (PG.format("127.0.0.1:5433", "nimbusdesk"), "main database"),
    (PG.format("127.0.0.1:5433", "postgres"), "must name the database 'nimbusdesk_test'"),
    (PG.format("127.0.0.1:5433", ""), "must name the database"),
    ("postgresql://postgres:postgres@127.0.0.1:5433/nimbusdesk_test", r"must use postgresql\+asyncpg"),
    (PG.format("127.0.0.1:5433", "nimbusdesk_test?sslmode=disable"), "query parameters"),
    ("postgresql+asyncpg://postgres:postgres@127.0.0.1:notaport/nimbusdesk_test", "invalid port"),
])
def test_rejected_database_urls(url, fragment):
    with pytest.raises(sc.StandConfigError, match=fragment):
        resolve(TEST_DATABASE_URL=url)


def test_custom_main_db_name_is_protected_too():
    with pytest.raises(sc.StandConfigError, match="main database"):
        resolve(POSTGRES_DB="nimbusdesk_test")


@pytest.mark.parametrize("url,ok", [
    ("http://127.0.0.1:6335", True), ("http://localhost:6335/", True), ("http://qdrant:6333", True),
    ("http://localhost:6333", False), ("http://127.0.0.1:6333", False), ("http://10.1.1.1:6335", False),
    ("grpc://127.0.0.1:6335", False), ("http://127.0.0.1:6335/collections", False),
])
def test_qdrant_urls(url, ok):
    if ok:
        assert resolve(TEST_QDRANT_URL=url).qdrant_port in (6333, 6335)
    else:
        with pytest.raises(sc.StandConfigError):
            resolve(TEST_QDRANT_URL=url)


def test_generic_ports_need_explicit_opt_in_even_if_published_there():
    with pytest.raises(sc.StandConfigError, match="TEST_ALLOWED_ENDPOINTS"):
        resolve(PG_PORT="5432")
    cfg = resolve(PG_PORT="5432", QDRANT_PORT="6333", TEST_ALLOWED_ENDPOINTS="127.0.0.1:5432, 127.0.0.1:6333")
    assert (cfg.pg_port, cfg.qdrant_port) == (5432, 6333)


def test_allowed_endpoints_never_allow_the_main_database():
    with pytest.raises(sc.StandConfigError, match="main database"):
        resolve(TEST_DATABASE_URL=PG.format("db.example.com:5432", "nimbusdesk"),
                TEST_ALLOWED_ENDPOINTS="db.example.com:5432")
    cfg = resolve(TEST_DATABASE_URL=PG.format("db.example.com:5432", "nimbusdesk_test"),
                  TEST_ALLOWED_ENDPOINTS="db.example.com:5432")
    assert cfg.pg_host == "db.example.com"


@pytest.mark.parametrize("raw", ["nohostport", ":5432", "h:x", "h:70000"])
def test_malformed_allowed_endpoints(raw):
    with pytest.raises(sc.StandConfigError):
        resolve(TEST_ALLOWED_ENDPOINTS=raw)


@pytest.mark.parametrize("key", ["PG_PORT", "QDRANT_PORT"])
def test_malformed_ports(key):
    with pytest.raises(sc.StandConfigError, match=key):
        resolve(**{key: "abc"})


def test_legacy_database_url_is_ignored():
    cfg = resolve(DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:5432/nimbusdesk",
                  QDRANT_URL="http://localhost:6333")
    assert (cfg.pg_port, cfg.pg_database, cfg.qdrant_port) == (5433, "nimbusdesk_test", 6335)


def test_errors_never_contain_the_password():
    secret = "s3cr3t-pass-xyz"
    for url in (f"postgresql+asyncpg://postgres:{secret}@localhost:5432/nimbusdesk_test",
                f"postgresql+asyncpg://postgres:{secret}@127.0.0.1:5433/nimbusdesk"):
        with pytest.raises(sc.StandConfigError) as e:
            resolve(TEST_DATABASE_URL=url)
        assert secret not in str(e.value)
    assert secret not in resolve(POSTGRES_PASSWORD=secret).describe()


def test_this_run_uses_the_test_database_and_prefixed_collections():
    from app.config import get_settings
    from app.rag.indexer import collection_name

    s = get_settings()
    assert s.database_url == os.environ["DATABASE_URL"] and s.database_url.endswith("/nimbusdesk_test")
    assert s.qdrant_url == os.environ["QDRANT_URL"]
    assert s.collection_prefix == "test_"
    assert collection_name("nimbus_kb") == "test_nimbus_kb" and collection_name("nimbus_memory") == "test_nimbus_memory"


@pytest.mark.parametrize("env,fragment", [
    ({"TEST_DATABASE_URL": PG.format("localhost:5432", "nimbusdesk_test")}, "generic postgres port"),
    ({"TEST_DATABASE_URL": PG.format("127.0.0.1:5433", "nimbusdesk")}, "main database"),
    ({"TEST_QDRANT_URL": "http://localhost:6333"}, "generic qdrant port"),
])
def test_pytest_aborts_before_any_test_on_unsafe_config(env, fragment):
    target = "tests/test_stand_config.py::test_defaults_are_this_projects_stand"
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target],
                       cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert r.returncode == 4, out
    assert "unsafe test stand configuration" in out and fragment in out
    assert "passed" not in out and "test stand (observed)" not in out
