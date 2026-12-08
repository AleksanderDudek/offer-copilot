"""One check of a requested model profile and per-task overrides, shared by ``POST /runs`` and
``POST /runs/estimate``: the same request is valid (or refused with the same message) for both."""

from __future__ import annotations

from collections.abc import Mapping

from agentkit.llm.capabilities import errors, validate_models_config
from agentkit.llm.config import ConfigError, get_models_config
from agentkit.llm.registry import resolve_profile


def check_model_choice(profile: str | None, overrides: Mapping[str, str] | None) -> str | None:
    """The active profile name (``None`` = the default models). ``ConfigError`` (→ 422) for an unknown profile,
    an override in the wrong form, a model missing from the catalog or one lacking a capability its task
    requires. Credentials are not checked."""
    active = resolve_profile(profile)
    issues = validate_models_config(get_models_config(), profile=active, overrides=dict(overrides or {}))
    errs = errors(issues)
    if errs:
        raise ConfigError("; ".join(f"{i.task or '-'} / {i.model or '-'}: {i.message}" for i in errs))
    return active
