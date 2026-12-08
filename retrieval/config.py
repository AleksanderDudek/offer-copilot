"""Retrieval configuration (``config/retrieval.yaml``, path overridable with ``RETRIEVAL_CONFIG_PATH``)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, model_validator

from agentkit.settings import get_agentkit_settings

ChunkStrategy = Literal["markdown_headers", "fixed", "semantic"]
ParserName = Literal["builtin", "docling"]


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


class RetrievalConfig(BaseModel):
    parsers: ParsersConfig = Field(default_factory=ParsersConfig)
    chunking: ChunkingConfig = Field(default_factory=ChunkingConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    rerank: RerankConfig = Field(default_factory=RerankConfig)


def config_path() -> Path:
    raw = os.environ.get("RETRIEVAL_CONFIG_PATH")
    if raw:
        p = Path(raw)
        return p if p.is_absolute() else get_agentkit_settings().root / p
    return get_agentkit_settings().root / "config" / "retrieval.yaml"


def load_retrieval_config(path: Path | None = None) -> RetrievalConfig:
    p = path or config_path()
    if not p.exists():
        return RetrievalConfig()
    return RetrievalConfig.model_validate(yaml.safe_load(p.read_text(encoding="utf-8")) or {})


@lru_cache(maxsize=1)
def get_retrieval_config() -> RetrievalConfig:
    return load_retrieval_config()
