"""Everything provider-specific lives here, switched on by catalog capabilities.

The rest of the code base talks about tasks, capabilities and LangChain messages only. If a new
provider needs a quirk handled, it goes in this module.
"""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain_core.messages import BaseMessage, SystemMessage

from agentkit.llm.config import ModelSpec, ProviderConfig, TaskConfig

# LangChain integration name per provider (``init_chat_model(model_provider=...)``).
_LANGCHAIN_PROVIDER = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google": "google_genai",
    "ollama": "ollama",
}

# Constructor argument that carries the API key, per LangChain integration.
_API_KEY_ARG = {"anthropic": "api_key", "openai": "api_key", "google_genai": "google_api_key"}

# Prompt caching only pays off above the model's minimum cacheable prefix (~1-4K tokens);
# shorter prompts are simply not cached, so the marker is harmless but pointless there.
CACHE_MIN_CHARS = 4000


def langchain_provider(provider: str, cfg: ProviderConfig) -> str:
    via = cfg.via or provider
    try:
        return _LANGCHAIN_PROVIDER[via]
    except KeyError as exc:
        raise ValueError(f"no LangChain integration mapped for provider {provider!r} (via {via!r})") from exc


def api_key_arg(lc_provider: str) -> str | None:
    return _API_KEY_ARG.get(lc_provider)


def chat_model_kwargs(lc_provider: str, task: TaskConfig, spec: ModelSpec) -> dict[str, Any]:
    """Constructor kwargs for ``init_chat_model``. Sampling/effort only when the model supports them."""
    kw: dict[str, Any] = {}
    if "temperature" in spec.caps and task.temperature is not None:
        kw["temperature"] = task.temperature
    effort = task.effort if "effort" in spec.caps else None

    if lc_provider == "anthropic":
        kw.update(timeout=task.timeout_s, max_retries=task.max_retries, max_tokens=task.max_tokens or 8000)
        if effort:
            kw["effort"] = effort
    elif lc_provider == "openai":
        # stream_usage: token counts in streamed answers. ChatOpenAI turns it on only for api.openai.com; vLLM,
        # OpenRouter and Azure (all "via: openai") support it too, and without it a stream reports no usage.
        kw.update(timeout=task.timeout_s, max_retries=task.max_retries, stream_usage=True)
        if task.max_tokens:
            kw["max_tokens"] = task.max_tokens
        if effort:
            kw["reasoning_effort"] = {"xhigh": "high", "max": "high"}.get(effort, effort)
    elif lc_provider == "google_genai":
        kw.update(timeout=task.timeout_s, max_retries=task.max_retries)
        if task.max_tokens:
            kw["max_output_tokens"] = task.max_tokens
    elif lc_provider == "ollama":
        if task.max_tokens:
            kw["num_predict"] = task.max_tokens
        # Small local reasoning models spend most of their budget thinking; keep it off unless asked.
        kw["reasoning"] = bool(effort)
        kw["client_kwargs"] = {"timeout": task.timeout_s}
    return kw


def pydantic_ai_settings(kind: str, task: TaskConfig, spec: ModelSpec) -> dict[str, Any]:
    """``ModelSettings`` for a Pydantic AI model (``kind`` as for LangChain: anthropic | openai | ollama).

    Same rules as :func:`chat_model_kwargs`: temperature and effort only when the model has the capability.
    """
    s: dict[str, Any] = {"timeout": task.timeout_s, "max_retries": task.max_retries}
    if task.max_tokens or kind == "anthropic":
        s["max_tokens"] = task.max_tokens or 8000
    if "temperature" in spec.caps and task.temperature is not None:
        s["temperature"] = task.temperature
    effort = task.effort if "effort" in spec.caps else None
    openai_effort = {"xhigh": "high", "max": "high"}.get(effort, effort) if effort else None
    if kind == "anthropic" and effort:
        s["anthropic_effort"] = effort
    elif kind == "openai" and openai_effort:
        s["openai_reasoning_effort"] = openai_effort
    elif kind == "ollama":
        # Ollama's OpenAI endpoint ignores the unified `thinking` setting and `think`; `reasoning_effort: none`
        # turns thinking off (checked on Ollama 0.40: 11 s → 0.1 s for a one-word answer from qwen3.5:2b).
        s["openai_reasoning_effort"] = openai_effort or "none"
    return s


def pydantic_ai_output_mode(spec: ModelSpec) -> str:
    """How a Pydantic AI agent should ask for structured output: ``native`` (JSON schema — what Claude 5.5 needs,
    it does not accept forced tool calls), ``tool`` (an output tool) or ``prompted`` (schema in the prompt)."""
    if "structured_output" in spec.caps:
        return "native"
    return "tool" if "tools" in spec.caps else "prompted"


class EntraUnavailableError(RuntimeError):
    """Microsoft Entra ID was asked for, but the Azure SDK (the ``azure`` extra) is not installed."""


def entra_sdk_available() -> bool:
    """Whether azure-identity is installed (the ``azure`` extra), checked without importing it. Without any azure
    package there is no ``azure`` namespace either, and ``find_spec`` raises instead of answering None."""
    try:
        return importlib.util.find_spec("azure.identity") is not None
    except ModuleNotFoundError:
        return False


def _import_token_provider() -> Callable[..., Callable[[], str]]:
    from azure.identity import get_bearer_token_provider

    return get_bearer_token_provider


def _entra_credential() -> Any:
    """``DefaultAzureCredential``: workload identity on AKS, a managed identity on a VM, ``az login`` locally."""
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential()


_token_providers: dict[str, tuple[Callable[[], str], Callable[[], Awaitable[str]]]] = {}


def entra_token_providers(scope: str) -> tuple[Callable[[], str], Callable[[], Awaitable[str]]]:
    """A sync and an async bearer-token provider for ``scope`` over one credential per scope (cached).

    The OpenAI SDK calls the provider before each request; the credential caches the token and refreshes it
    before it expires. Azure Foundry's OpenAI v1 endpoint takes ``https://ai.azure.com/.default``."""
    if scope not in _token_providers:
        try:
            make = _import_token_provider()
            credential = _entra_credential()
        except ImportError as exc:
            raise EntraUnavailableError(
                "Microsoft Entra ID for model calls needs the Azure SDK: `uv sync --extra azure` "
                "(image: `docker build --build-arg EXTRAS=azure`), or set the provider's API key"
            ) from exc
        sync = make(credential, scope)

        async def token() -> str:  # the sync credential may do I/O: off the event loop
            return await asyncio.to_thread(sync)

        _token_providers[scope] = (sync, token)
    return _token_providers[scope]


def clear_token_providers() -> None:
    _token_providers.clear()


def ollama_openai_base_url(base_url: str) -> str:
    """Ollama's OpenAI-compatible endpoint (``/v1``) from the native base URL in ``models.yaml``."""
    base = base_url.rstrip("/")
    return base if base.endswith("/v1") else f"{base}/v1"


def structured_output_method(lc_provider: str) -> str | None:
    """Method for ``with_structured_output``.

    Anthropic: native JSON-schema output. The LangChain default (a forced tool call) is rejected by
    Claude 5.5 models, which do not accept ``tool_choice`` of type ``any``/``tool``.
    """
    return {"anthropic": "json_schema", "openai": "json_schema", "ollama": "json_schema"}.get(lc_provider)


def prepare_messages(messages: Sequence[BaseMessage], lc_provider: str, spec: ModelSpec) -> list[BaseMessage]:
    """Mark long system prompts for Anthropic prompt caching when the model supports it."""
    if lc_provider != "anthropic" or "prompt_caching" not in spec.caps:
        return list(messages)
    out: list[BaseMessage] = []
    for m in messages:
        if isinstance(m, SystemMessage) and isinstance(m.content, str) and len(m.content) >= CACHE_MIN_CHARS:
            m = SystemMessage(
                content=[{"type": "text", "text": m.content, "cache_control": {"type": "ephemeral"}}]
            )
        out.append(m)
    return out


def is_refusal(message: BaseMessage) -> bool:
    meta: dict[str, Any] = getattr(message, "response_metadata", None) or {}
    extra: dict[str, Any] = getattr(message, "additional_kwargs", None) or {}
    return bool(
        meta.get("stop_reason") == "refusal"  # Anthropic
        or meta.get("finish_reason") == "content_filter"  # OpenAI-compatible
        or extra.get("refusal")
    )


def is_truncated(message: BaseMessage) -> bool:
    meta: dict[str, Any] = getattr(message, "response_metadata", None) or {}
    return meta.get("stop_reason") == "max_tokens" or meta.get("finish_reason") == "length"
