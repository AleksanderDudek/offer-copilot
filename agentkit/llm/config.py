"""Load ``config/models.yaml`` and resolve the effective model for each task.

Layering, later wins:  tasks -> profiles[profile] -> env ``MODEL__<TASK>`` -> request overrides.
"""

from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

Capability = Literal["tools", "structured_output", "prompt_caching", "long_context", "temperature", "effort"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]

ENV_PREFIX = "MODEL__"


class ConfigError(ValueError):
    """Invalid model configuration or override."""


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key_env: str | None = None
    api_key_optional: bool = False  # e.g. a self-hosted vLLM: send a placeholder when the env var is unset
    base_url: str | None = None
    base_url_env: str | None = None
    via: str | None = None  # e.g. openrouter speaks the openai protocol
    max_concurrency: int | None = Field(default=None, ge=1)  # calls in flight per process; None = unlimited
    # Microsoft Entra ID (Azure): with a scope, the key is optional; without it, a token for this scope is sent
    entra_scope: str | None = None
    # A provider with no endpoint of its own (Azure): without its base URL the client library would fall back to
    # its default (api.openai.com), so a missing or foreign URL is a configuration problem, never a default.
    base_url_required: bool = False
    # Host suffixes the base URL must end with (https only), e.g. [".openai.azure.com"]; empty = any host
    base_url_hosts: list[str] = Field(default_factory=list)

    def has_credentials(self, env: Mapping[str, str] | None = None) -> bool:
        """No key needed, the key optional or set, or Entra ID available instead of it."""
        env = os.environ if env is None else env
        return (
            not self.api_key_env
            or self.api_key_optional
            or bool(env.get(self.api_key_env))
            or bool(self.entra_scope)
        )

    def base_url_problem(self, env: Mapping[str, str] | None = None) -> str | None:
        """Why this provider's base URL cannot be used (missing although required, not https, or a host outside
        ``base_url_hosts``), or None. Names the variable, never its value's secrets (a URL holds none)."""
        url = self.resolved_base_url(env)
        where = self.base_url_env or "base_url"
        if not url:
            return (
                f"{where} is not set (this provider has no default endpoint)"
                if self.base_url_required
                else None
            )
        if not self.base_url_hosts:
            return None
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not any(
            host.endswith(suffix.lower()) for suffix in self.base_url_hosts
        ):
            return f"{where} must be an https URL on {', '.join(self.base_url_hosts)}"
        return None

    def uses_entra(self, env: Mapping[str, str] | None = None) -> bool:
        env = os.environ if env is None else env
        return bool(self.entra_scope) and not (self.api_key_env and env.get(self.api_key_env))

    def resolved_base_url(self, env: Mapping[str, str] | None = None) -> str | None:
        env = os.environ if env is None else env
        if self.base_url_env and env.get(self.base_url_env):
            return env[self.base_url_env]
        return self.base_url


class ModelSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    caps: frozenset[Capability] = frozenset()
    price_in: float = 0.0
    price_out: float = 0.0
    price_cache_read: float | None = None
    price_cache_write: float | None = None


class TaskConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    requires: frozenset[Capability] = frozenset()
    temperature: float | None = None
    effort: Effort | None = None
    max_tokens: int | None = None
    timeout_s: float = 120.0
    max_retries: int = 2
    fallbacks: tuple[str, ...] = ()
    # Upper bound for the prompt this task builds (estimated tokens); see agentkit.context.
    context_budget_tokens: int | None = None

    @field_validator("model", "fallbacks")
    @classmethod
    def _has_provider(cls, v: Any) -> Any:
        for item in [v] if isinstance(v, str) else v:
            if ":" not in item:
                raise ValueError(f"model id must be 'provider:model', got {item!r}")
        return v

    @property
    def candidates(self) -> tuple[str, ...]:
        return (self.model, *self.fallbacks)


class TaskOverlay(BaseModel):
    """Partial task config used by profiles: only the fields it sets are applied."""

    model_config = ConfigDict(extra="forbid")

    model: str | None = None
    requires: frozenset[Capability] | None = None
    temperature: float | None = None
    effort: Effort | None = None
    max_tokens: int | None = None
    timeout_s: float | None = None
    max_retries: int | None = None
    fallbacks: tuple[str, ...] | None = None
    context_budget_tokens: int | None = None


class ProfileConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    all_tasks: TaskOverlay | None = None
    tasks: dict[str, TaskOverlay] = Field(default_factory=dict)


class EmbeddingsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str


class ModelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: dict[str, ProviderConfig]
    models: dict[str, ModelSpec]
    tasks: dict[str, TaskConfig]
    embeddings: EmbeddingsConfig
    profiles: dict[str, ProfileConfig] = Field(default_factory=dict)

    # ---- catalog -------------------------------------------------------------------------

    def spec_for(self, model_id: str) -> ModelSpec | None:
        """Exact catalog entry first, then glob patterns such as ``ollama:*``."""
        if model_id in self.models:
            return self.models[model_id]
        for pattern, spec in self.models.items():
            if any(ch in pattern for ch in "*?[") and fnmatch.fnmatchcase(model_id, pattern):
                return spec
        return None

    # ---- resolution ----------------------------------------------------------------------

    def effective_tasks(
        self,
        profile: str | None = None,
        overrides: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, TaskConfig]:
        env = os.environ if env is None else env
        tasks = {name: cfg.model_copy() for name, cfg in self.tasks.items()}

        if profile:
            if profile not in self.profiles:
                raise ConfigError(f"unknown model profile {profile!r}; known: {sorted(self.profiles)}")
            prof = self.profiles[profile]
            for name in tasks:
                if prof.all_tasks is not None:
                    tasks[name] = _apply_overlay(tasks[name], prof.all_tasks)
                if name in prof.tasks:
                    tasks[name] = _apply_overlay(tasks[name], prof.tasks[name])
            unknown = set(prof.tasks) - set(tasks)
            if unknown:
                raise ConfigError(f"profile {profile!r} names unknown tasks: {sorted(unknown)}")

        for key, value in env.items():
            if key.startswith(ENV_PREFIX) and value.strip():
                name = key[len(ENV_PREFIX) :].lower()
                if name not in tasks:
                    raise ConfigError(f"{key} names unknown task {name!r}")
                tasks[name] = _apply_override(tasks[name], value)

        for name, value in (overrides or {}).items():
            if name not in tasks:
                raise ConfigError(f"override names unknown task {name!r}; known: {sorted(tasks)}")
            tasks[name] = _apply_override(tasks[name], value)

        return tasks

    def task(
        self,
        name: str,
        profile: str | None = None,
        overrides: Mapping[str, str] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> TaskConfig:
        tasks = self.effective_tasks(profile, overrides, env)
        if name not in tasks:
            raise ConfigError(f"unknown task {name!r}")
        return tasks[name]


def _apply_overlay(base: TaskConfig, overlay: TaskOverlay) -> TaskConfig:
    data = base.model_dump()
    data.update(overlay.model_dump(exclude_unset=True))
    return TaskConfig.model_validate(data)


def parse_override(value: str) -> tuple[str, tuple[str, ...]]:
    """``"a:x|b:y"`` -> ("a:x", ("b:y",))."""
    parts = [p.strip() for p in value.split("|") if p.strip()]
    if not parts:
        raise ConfigError("empty model override")
    for p in parts:
        if ":" not in p:
            raise ConfigError(f"model override must be 'provider:model', got {p!r}")
    return parts[0], tuple(parts[1:])


def _apply_override(base: TaskConfig, value: str) -> TaskConfig:
    model, fallbacks = parse_override(value)
    return base.model_copy(update={"model": model, "fallbacks": fallbacks})


def load_models_config(path: Path) -> ModelsConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"models config not found: {path}") from exc
    try:
        return ModelsConfig.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(f"invalid {path.name}: {exc}") from exc


# ---- process-wide config (tests replace it with set_models_config) ------------------------

_override_config: ModelsConfig | None = None


@lru_cache(maxsize=1)
def _default_config() -> ModelsConfig:
    from agentkit.settings import get_agentkit_settings

    return load_models_config(get_agentkit_settings().models_config_path)


def get_models_config() -> ModelsConfig:
    return _override_config if _override_config is not None else _default_config()


def set_models_config(cfg: ModelsConfig | None) -> None:
    """Replace the process-wide config (``None`` restores the file). Clears model caches."""
    global _override_config
    _override_config = cfg
    from agentkit.llm import registry

    registry.clear_cache()


def split_model_id(model_id: str) -> tuple[str, str]:
    provider, _, name = model_id.partition(":")
    return provider, name
