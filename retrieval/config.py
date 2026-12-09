"""Retrieval configuration (``config/retrieval.yaml``, path overridable with ``RETRIEVAL_CONFIG_PATH``).

A few keys also take an environment override (:class:`RetrievalEnv`), so a deployment (the Helm overlay) switches
backends without replacing the file. The effective configuration is what the profile KB's cache key hashes."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentkit.settings import get_agentkit_settings

# the repository's .env, as app.config reads it: a process started from another directory sees the same settings
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"

ChunkStrategy = Literal["markdown_headers", "fixed", "semantic"]
ParserName = Literal["builtin", "docling", "azure_document_intelligence"]
RetrievalBackend = Literal["pg", "azure_ai_search"]


class SemanticConfig(BaseModel):
    breakpoint_percentile: float = Field(90, gt=0, lt=100)
    min_chars: int = Field(200, ge=0)


class ChunkingConfig(BaseModel):
    strategy: ChunkStrategy = "markdown_headers"
    max_chars: int = Field(1500, ge=200, le=20_000)
    overlap_chars: int = Field(200, ge=0)
    semantic: SemanticConfig = Field(default_factory=SemanticConfig)

    @model_validator(mode="after")
    def _overlap_smaller_than_window(self) -> ChunkingConfig:
        if self.overlap_chars >= self.max_chars // 2:
            raise ValueError("overlap_chars must be less than half of max_chars")
        return self


class SearchConfig(BaseModel):
    k: int = Field(6, ge=1, le=50)
    candidates: int = Field(20, ge=1, le=200)
    rrf_k: int = Field(60, ge=1)


class RerankConfig(BaseModel):
    enabled: bool = False
    model: str = "Xenova/ms-marco-MiniLM-L-6-v2"


class ParsersConfig(BaseModel):
    prefer: list[ParserName] = Field(default=["builtin"], min_length=1)  # pydantic copies the default


class AzureAISearchConfig(BaseModel):
    # Azure's index naming: lowercase letters, digits and single dashes, starting and ending with a letter or digit
    index: str = Field(default="offer-copilot-chunks", max_length=128, pattern=r"^[a-z0-9](?:-?[a-z0-9])*$")


class RetrievalConfig(BaseModel):
    # who ranks the chunks for `search`; Postgres stays the system of record either way (ADR 0019)
    backend: RetrievalBackend = "pg"
    azure_ai_search: AzureAISearchConfig = Field(default_factory=AzureAISearchConfig)
    parsers: ParsersConfig = Field(default_factory=ParsersConfig)
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    rerank: RerankConfig = Field(default_factory=RerankConfig)


class RetrievalEnv(BaseSettings):
    """Environment (or ``.env``) overrides of ``retrieval.yaml``."""

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore", env_ignore_empty=True)

    # parsers.prefer, comma-separated: e.g. builtin,azure_document_intelligence
    document_parsers: str | None = None
    # backend: pg | azure_ai_search
    retrieval_backend: str | None = None
    # azure_ai_search.index: one index per environment on a shared search service
    azure_search_index: str | None = None


def config_path() -> Path:
    raw = os.environ.get("RETRIEVAL_CONFIG_PATH")
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else get_agentkit_settings().root / p
    return get_agentkit_settings().root / "config" / "retrieval.yaml"


def load_retrieval_config(path: Path | None = None, env: RetrievalEnv | None = None) -> RetrievalConfig:
    p = path or config_path()
    data: dict[str, Any] = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    env = env or RetrievalEnv()
    if env.document_parsers:
        names = [n.strip() for n in env.document_parsers.split(",") if n.strip()]
        data["parsers"] = {**(data.get("parsers") or {}), "prefer": names}
    if env.retrieval_backend:
        data["backend"] = env.retrieval_backend.strip()
    if env.azure_search_index:
        data["azure_ai_search"] = {
            **(data.get("azure_ai_search") or {}),
            "index": env.azure_search_index.strip(),
        }
    return RetrievalConfig.model_validate(data)


@lru_cache(maxsize=1)
def get_retrieval_config() -> RetrievalConfig:
    return load_retrieval_config()
