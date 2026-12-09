"""Model registry: the only place chat-model clients are constructed.

``get_model(task)`` returns the task's primary model; ``get_runnable(task)`` the primary with
``.with_fallbacks`` attached. Graph code uses the higher-level helpers in ``agentkit.llm.structured``,
which walk the same candidate list explicitly so they can record *which* model answered.

Pydantic AI models come from the same catalog and task settings: ``get_pydantic_ai_model(task)`` (primary,
with a ``FallbackModel`` over the fallbacks) or, per candidate, ``Candidate.build_pydantic_ai`` used by
``agentkit.llm.agents.run_agent``. The fake provider maps to Pydantic AI's ``FunctionModel``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable

from agentkit.llm import fake, provider_features
from agentkit.llm.capabilities import not_allowed_message
from agentkit.llm.config import ConfigError, ModelSpec, TaskConfig, get_models_config, split_model_id

if TYPE_CHECKING:
    from pydantic import BaseModel
    from pydantic_ai.models import Model


class MissingCredentialsError(RuntimeError):
    """The provider's API key env var is not set."""


class UnsupportedProviderError(RuntimeError):
    """The provider has no integration for this model stack (e.g. Google for Pydantic AI without the extra)."""


class ProviderNotAllowedError(MissingCredentialsError):
    """``MODEL_PROVIDERS`` excludes the provider. Handled like missing credentials: a primary model fails, a
    fallback outside the allowed providers is skipped (no request leaves the allowed set)."""


@dataclass(frozen=True)
class _Credentials:
    key: str | None
    entra_scope: str | None  # set: send a Microsoft Entra ID token for this scope instead of a key
    base_url: str | None


_cache: dict[tuple[Any, ...], BaseChatModel] = {}
_pai_cache: dict[tuple[Any, ...], Model] = {}

# Sentinel meaning "use MODEL_PROFILE from the environment".
DEFAULT_PROFILE = None


def clear_cache() -> None:
    _cache.clear()
    _pai_cache.clear()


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

    @property
    def max_concurrency(self) -> int | None:
        cfg = get_models_config().providers.get(self.provider)
        return cfg.max_concurrency if cfg else None

    def build(self) -> BaseChatModel:
        if self._model is None:
            self._model = build_chat_model(self.model_id, self.task)
        return self._model

    def build_pydantic_ai(self, schema: type[BaseModel] | None = None) -> Model:
        """Pydantic AI model for this candidate (``schema`` tells a fake which answer to script)."""
        return build_pydantic_ai_model(self.model_id, self.task, schema=schema)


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

    creds = _credentials(provider, model_id, env)
    arg = provider_features.api_key_arg(lc_provider)
    if creds.entra_scope:
        _require_openai_protocol(lc_provider, model_id)
        kwargs["api_key"] = _token_providers(creds.entra_scope)[
            0
        ]  # ChatOpenAI runs it in an executor for async
    elif creds.key and arg:
        kwargs[arg] = creds.key
    if creds.base_url:
        kwargs["base_url"] = creds.base_url

    model: BaseChatModel = init_chat_model(name, model_provider=lc_provider, **kwargs)
    _cache[key] = model
    return model


def _credentials(provider: str, model_id: str, env: Mapping[str, str]) -> _Credentials:
    """Key (or Entra ID scope) and base URL for a provider. Raises :class:`MissingCredentialsError` when a key is
    required and missing, :class:`ProviderNotAllowedError` when ``MODEL_PROVIDERS`` excludes the provider."""
    from agentkit.settings import get_agentkit_settings

    allowed = get_agentkit_settings().allowed_providers
    if allowed is not None and provider not in allowed:
        raise ProviderNotAllowedError(f"{model_id}: {not_allowed_message(provider, allowed)}")
    pcfg = get_models_config().providers[provider]
    if url_problem := pcfg.base_url_problem(env):  # never let the client library pick its default endpoint
        raise MissingCredentialsError(f"{url_problem} (needed for {model_id})")
    base_url = pcfg.resolved_base_url(env)
    if pcfg.uses_entra(env):
        return _Credentials(None, pcfg.entra_scope, base_url)
    api_key: str | None = None
    if pcfg.api_key_env:
        api_key = env.get(pcfg.api_key_env) or ("EMPTY" if pcfg.api_key_optional else None)
        if not api_key:
            raise MissingCredentialsError(f"{pcfg.api_key_env} is not set (needed for {model_id})")
    return _Credentials(api_key, None, base_url)


def _token_providers(scope: str) -> tuple[Any, Any]:
    try:
        return provider_features.entra_token_providers(scope)
    except provider_features.EntraUnavailableError as exc:
        raise MissingCredentialsError(str(exc)) from exc


def _require_openai_protocol(kind: str, model_id: str) -> None:
    if kind != "openai":
        raise UnsupportedProviderError(f"{model_id}: Entra ID tokens are sent only over the OpenAI protocol")


def build_pydantic_ai_model(
    model_id: str,
    task: TaskConfig,
    env: Mapping[str, str] | None = None,
    *,
    schema: type[BaseModel] | None = None,
) -> Model:
    """A Pydantic AI ``Model`` for ``model_id`` with the task's settings (timeout, retries, limits, effort)."""
    env = os.environ if env is None else env
    cfg = get_models_config()
    provider, name = split_model_id(model_id)
    spec = cfg.spec_for(model_id)
    if spec is None:
        raise ConfigError(f"model {model_id!r} is not in the catalog")
    if provider == "fake":
        return fake.function_model(fake.get_fake(name), schema, model_name=model_id)
    if provider not in cfg.providers:
        raise ConfigError(f"unknown provider {provider!r}")
    kind = provider_features.langchain_provider(provider, cfg.providers[provider])
    settings: Any = provider_features.pydantic_ai_settings(kind, task, spec)
    key = (model_id, tuple(sorted((k, repr(v)) for k, v in settings.items())))
    if key in _pai_cache:
        return _pai_cache[key]
    creds = _credentials(provider, model_id, env)
    api_key, base_url = creds.key, creds.base_url
    model: Model
    if creds.entra_scope:
        _require_openai_protocol(kind, model_id)
    if kind == "anthropic":
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        model = AnthropicModel(
            name, provider=AnthropicProvider(api_key=api_key, base_url=base_url), settings=settings
        )
    elif kind == "openai":
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        # an Entra ID scope: the async token provider, which the OpenAI SDK awaits before each request
        auth: Any = _token_providers(creds.entra_scope)[1] if creds.entra_scope else api_key
        model = OpenAIChatModel(
            name, provider=OpenAIProvider(api_key=auth, base_url=base_url), settings=settings
        )
    elif kind == "ollama":
        from pydantic_ai.models.ollama import OllamaModel
        from pydantic_ai.providers.ollama import OllamaProvider

        url = provider_features.ollama_openai_base_url(base_url or "http://localhost:11434")
        model = OllamaModel(name, provider=OllamaProvider(base_url=url, api_key=api_key), settings=settings)
    else:
        raise UnsupportedProviderError(f"no Pydantic AI integration configured for {provider!r} ({model_id})")
    _pai_cache[key] = model
    return model


def get_pydantic_ai_model(
    task: str,
    overrides: Mapping[str, str] | None = None,
    profile: str | None = DEFAULT_PROFILE,
    *,
    schema: type[BaseModel] | None = None,
) -> Model:
    """The task's primary model for Pydantic AI, wrapped in a ``FallbackModel`` over the fallbacks that can be
    built. ``agentkit.llm.agents.run_agent`` walks the candidates itself instead, to record usage per model."""
    from pydantic_ai.models.fallback import FallbackModel

    built: list[Model] = []
    for c in get_candidates(task, overrides, profile):
        try:
            built.append(c.build_pydantic_ai(schema))
        except (MissingCredentialsError, UnsupportedProviderError, LookupError):
            if c.index == 0:  # like get_runnable: the primary must exist, fallbacks are best effort
                raise
    return built[0] if len(built) == 1 else FallbackModel(built[0], *built[1:])


def get_task_config(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> TaskConfig:
    return get_models_config().task(task, resolve_profile(profile), overrides)


def context_budget(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> int | None:
    """``context_budget_tokens`` of the task (estimated prompt tokens; see ``agentkit.context``)."""
    return get_task_config(task, overrides, profile).context_budget_tokens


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
