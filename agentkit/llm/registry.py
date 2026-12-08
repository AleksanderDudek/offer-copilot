"""Model registry: the only place chat-model clients are constructed.

``get_model(task)`` returns the task's primary model; ``get_runnable(task)`` the primary with
``.with_fallbacks`` attached. Graph code uses the higher-level helpers in ``agentkit.llm.structured``,
which walk the same candidate list explicitly so they can record *which* model answered.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable

from agentkit.llm import fake, provider_features
from agentkit.llm.config import ConfigError, ModelSpec, TaskConfig, get_models_config, split_model_id


class MissingCredentialsError(RuntimeError):
    """The provider's API key env var is not set."""


_cache: dict[tuple[Any, ...], BaseChatModel] = {}

# Sentinel meaning "use MODEL_PROFILE from the environment".
DEFAULT_PROFILE = None


def clear_cache() -> None:
    _cache.clear()


def resolve_profile(profile: str | None) -> str | None:
    if profile is None:
        from agentkit.settings import get_agentkit_settings

        profile = get_agentkit_settings().model_profile
    return profile if profile and profile != "default" else None


@dataclass
class Candidate:
    index: int
    model_id: str
    spec: ModelSpec
    task: TaskConfig
    _model: BaseChatModel | None = field(default=None, repr=False)

    @property
    def provider(self) -> str:
        return split_model_id(self.model_id)[0]

    @property
    def lc_provider(self) -> str:
        if self.provider == "fake":
            return "fake"
        cfg = get_models_config().providers[self.provider]
        return provider_features.langchain_provider(self.provider, cfg)

    def build(self) -> BaseChatModel:
        if self._model is None:
            self._model = build_chat_model(self.model_id, self.task)
        return self._model


def build_chat_model(model_id: str, task: TaskConfig, env: Mapping[str, str] | None = None) -> BaseChatModel:
    env = os.environ if env is None else env
    cfg = get_models_config()
    provider, name = split_model_id(model_id)
    spec = cfg.spec_for(model_id)
    if spec is None:
        raise ConfigError(f"model {model_id!r} is not in the catalog")
    if provider == "fake":
        return fake.get_fake(name)
    if provider not in cfg.providers:
        raise ConfigError(f"unknown provider {provider!r}")

    pcfg = cfg.providers[provider]
    lc_provider = provider_features.langchain_provider(provider, pcfg)
    kwargs = provider_features.chat_model_kwargs(lc_provider, task, spec)
    key = (model_id, tuple(sorted((k, repr(v)) for k, v in kwargs.items())))
    if key in _cache:
        return _cache[key]

    if pcfg.api_key_env:
        api_key = env.get(pcfg.api_key_env) or ("EMPTY" if pcfg.api_key_optional else None)
        if not api_key:
            raise MissingCredentialsError(f"{pcfg.api_key_env} is not set (needed for {model_id})")
        arg = provider_features.api_key_arg(lc_provider)
        if arg:
            kwargs[arg] = api_key
    base_url = pcfg.resolved_base_url(env)
    if base_url:
        kwargs["base_url"] = base_url

    model: BaseChatModel = init_chat_model(name, model_provider=lc_provider, **kwargs)
    _cache[key] = model
    return model


def get_task_config(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> TaskConfig:
    return get_models_config().task(task, resolve_profile(profile), overrides)


def get_candidates(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> list[Candidate]:
    cfg = get_models_config()
    tcfg = get_task_config(task, overrides, profile)
    out: list[Candidate] = []
    for i, model_id in enumerate(tcfg.candidates):
        spec = cfg.spec_for(model_id)
        if spec is None:
            raise ConfigError(f"task {task!r}: model {model_id!r} is not in the catalog")
        out.append(Candidate(index=i, model_id=model_id, spec=spec, task=tcfg))
    return out


def get_model(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> BaseChatModel:
    """Primary chat model for ``task`` (configured with the task's timeout, retries, limits)."""
    return get_candidates(task, overrides, profile)[0].build()


def get_runnable(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> Runnable[Any, Any]:
    """Primary model with LangChain ``.with_fallbacks`` over the configured fallbacks.

    Fallbacks whose client cannot be built (e.g. missing key) are skipped.
    """
    cands = get_candidates(task, overrides, profile)
    primary = cands[0].build()
    backups: list[BaseChatModel] = []
    for c in cands[1:]:
        try:
            backups.append(c.build())
        except (MissingCredentialsError, LookupError):
            continue
    return primary.with_fallbacks(backups) if backups else primary
