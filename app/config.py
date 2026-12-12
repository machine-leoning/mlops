from __future__ import annotations

import hashlib
import json
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "NimbusDesk Support Agent"
    app_version: str = "0.2.0"
    environment: str = "development"
    log_sql: bool = False

    database_url: str = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5433/nimbusdesk"
    qdrant_url: str = "http://127.0.0.1:6335"
    external_service_url: str = "http://127.0.0.1:8001"

    agent_config: str = "baseline"
    configs_dir: Path = ROOT / "configs"
    data_dir: Path = ROOT / "data"

    test_mode: bool = False
    admin_token: str | None = None

    ticket_grant_secret: SecretStr | None = None
    ticket_grant_ttl_s: int = Field(default=120, ge=10, le=300)

    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "nimbusdesk-agent"

    collection_prefix: str = ""
    hf_offline: bool = False


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["openai_compat", "mock"]
    base_url: str
    api_key_env: str
    model: str
    temperature: float = 0.2
    top_p: float = 1.0
    seed: int | None = None
    reasoning_effort: str | None = None
    max_output_tokens: int = 900
    request_timeout_s: float = 40
    first_token_timeout_s: float = 25
    max_retries: int = 3
    retry_base_delay_s: float = 1.0
    retry_max_delay_s: float = 12.0
    tpm_limit: int = 0
    context_window: int = 131072


class PromptConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system_file: str
    version: str


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: str


class RetrievalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    embedding_model: str
    collection: str
    chunk_max_chars: int = 420
    chunk_overlap_sentences: int = 1
    prefetch: bool = True
    candidates: int = 8
    top_k: int = 4
    min_score: float = 0.8
    injection_policy: Literal["quarantine", "drop", "pass"] = "quarantine"


class MemoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection: str
    top_k: int = 3
    min_score: float = 0.78


class ContextConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_input_tokens: int = 6000
    history_messages: int = 6
    max_doc_chars_total: int = 2400
    max_memory_chars_total: int = 600


class BudgetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_llm_calls: int = 4
    max_tool_calls: int = 5
    max_identical_tool_calls: int = 1
    max_request_seconds: float = 90
    max_user_message_chars: int = 2000
    max_concurrent_requests: int = 4
    queue_timeout_s: float = 30


class ExternalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeout_s: float = 5
    write_timeout_s: float = 4
    max_retries: int = 2


class PricingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: str = "USD"
    input_per_mtok: float
    output_per_mtok: float
    source: str
    retrieved: str
    note: str = ""


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    description: str = ""
    llm: LLMConfig
    prompt: PromptConfig
    tools: ToolsConfig
    retrieval: RetrievalConfig
    memory: MemoryConfig
    context: ContextConfig
    budget: BudgetConfig
    external: ExternalConfig
    pricing: PricingConfig

    system_prompt: str = Field(default="", exclude=True)
    config_version: str = Field(default="", exclude=True)

    def manifest(self) -> dict:
        from app.rag.indexer import corpus_fingerprint

        return {
            "config_name": self.name,
            "config_version": self.config_version,
            "model": self.llm.model,
            "provider": self.llm.provider,
            "prompt_version": self.prompt.version,
            "tools_schema_version": self.tools.schema_version,
            "embedding_model": self.retrieval.embedding_model,
            "corpus_fingerprint": corpus_fingerprint(),
            "code_fingerprint": code_fingerprint(),
            "git_commit": git_commit(),
        }


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_agent_config(name: str, configs_dir: Path | None = None) -> AgentConfig:
    configs_dir = configs_dir or get_settings().configs_dir
    path = configs_dir / f"{name}.yaml"
    raw_bytes = path.read_bytes()
    raw = yaml.safe_load(raw_bytes)
    cfg = AgentConfig.model_validate(raw)
    prompt_path = ROOT / cfg.prompt.system_file
    prompt_text = prompt_path.read_text(encoding="utf-8")
    cfg.system_prompt = prompt_text

    from app.tools.schemas import tool_schema_fingerprint

    canonical = json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()
    digest = _sha(canonical + prompt_text.encode() + tool_schema_fingerprint().encode())
    cfg.config_version = f"{cfg.name}-{digest[:12]}"
    return cfg


@lru_cache
def get_settings() -> Settings:
    return Settings()


_active: AgentConfig | None = None


def get_agent_config() -> AgentConfig:
    global _active
    if _active is None:
        _active = load_agent_config(get_settings().agent_config)
    return _active


def set_agent_config(cfg: AgentConfig | None) -> None:
    global _active
    _active = cfg


@lru_cache
def code_fingerprint() -> str:
    h = hashlib.sha256()
    for path in sorted([*ROOT.glob("app/**/*.py"), *ROOT.glob("external_service/**/*.py")]):
        h.update(str(path.relative_to(ROOT)).encode())
        h.update(path.read_bytes())
    return h.hexdigest()[:12]


@lru_cache
def git_commit() -> str:
    import os

    if os.environ.get("GIT_COMMIT"):
        return os.environ["GIT_COMMIT"]
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True, timeout=2
        )
        sha = out.stdout.strip() or "unknown"
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True, timeout=2
        ).stdout.strip()
        return f"{sha}{'-dirty' if dirty else ''}"
    except Exception:
        return "unknown"
