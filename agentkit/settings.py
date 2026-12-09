"""Settings of the agentkit layers (model router, embeddings, prompt library).

``agentkit`` never imports the host application. By default it reads the environment (and ``.env`` in the
working directory), resolving relative paths against ``AGENTKIT_ROOT`` (or the working directory). A host
application that has its own settings object registers a provider with :func:`set_settings_provider`, so
both always agree (Offer Copilot does this in ``app/config.py``).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _root() -> Path:
    return Path(os.environ.get("AGENTKIT_ROOT") or Path.cwd()).resolve()


class AgentkitSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", protected_namespaces=())

    root: Path = Path(".")
    models_config_path: Path = Path("config/models.yaml")
    prompts_dir: Path = Path("prompts")
    prompts_config_path: Path = Path("config/prompts.yaml")
    model_profile: str | None = None
    # MODEL_PROVIDERS: comma-separated providers a model may come from ("azure" keeps every call in the tenant);
    # empty = any. Start-up, requests and the router refuse others (specs/015 AC4).
    model_providers: str | None = None
    # Overrides `embeddings.model` from models.yaml (tests and CI use "hash:256": offline, deterministic).
    embeddings_model: str | None = None
    fastembed_cache_dir: Path = Path(".cache/fastembed")

    @property
    def allowed_providers(self) -> frozenset[str] | None:
        names = frozenset(p.strip() for p in (self.model_providers or "").split(",") if p.strip())
        return names or None

    @model_validator(mode="after")
    def _absolute(self) -> AgentkitSettings:
        root = self.root if self.root.is_absolute() else (_root() / self.root).resolve()
        self.root = root
        for name in ("models_config_path", "prompts_dir", "prompts_config_path", "fastembed_cache_dir"):
            value: Path = getattr(self, name)
            if not value.is_absolute():
                setattr(self, name, root / value)
        return self


_provider: Callable[[], AgentkitSettings] | None = None
_declared_tasks: list[str] = []


@lru_cache(maxsize=1)
def _from_env() -> AgentkitSettings:
    return AgentkitSettings()


def get_agentkit_settings() -> AgentkitSettings:
    return _provider() if _provider is not None else _from_env()


def set_settings_provider(provider: Callable[[], AgentkitSettings] | None) -> None:
    """Let the host application supply settings (``None`` restores environment-based settings)."""
    global _provider
    _provider = provider
    _from_env.cache_clear()


def declare_tasks(names: Iterable[str]) -> None:
    """Tasks the host code calls. Validation reports any of them missing from ``models.yaml``."""
    for name in names:
        if name not in _declared_tasks:
            _declared_tasks.append(name)


def declared_tasks() -> tuple[str, ...]:
    return tuple(_declared_tasks)
