"""Static validation of the model configuration, run at startup and reported by ``/health``.

A task's ``requires`` must be a subset of the capabilities of its model *and* of every fallback,
otherwise a fallback would fail in a way nobody tested. Missing API keys are warnings, not errors:
a provider that no task uses must not block startup.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Literal

from agentkit.llm import provider_features
from agentkit.llm.config import ConfigError, ModelsConfig, TaskConfig, split_model_id
from agentkit.settings import declared_tasks, get_agentkit_settings


@dataclass(frozen=True)
class ConfigIssue:
    level: Literal["error", "warning"]
    message: str
    task: str | None = None
    model: str | None = None
    profile: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


def credentials_problem(cfg: ModelsConfig, model_id: str, env: Mapping[str, str] | None = None) -> str | None:
    """Why ``model_id`` cannot be called with this environment, or None: a missing key, a missing or foreign
    endpoint for a provider without a default one, or Microsoft Entra ID without the Azure SDK."""
    env = os.environ if env is None else env
    provider, _ = split_model_id(model_id)
    pcfg = cfg.providers.get(provider)
    if pcfg is None:
        return f"unknown provider {provider!r}"
    if url_problem := pcfg.base_url_problem(env):
        return url_problem
    if not pcfg.has_credentials(env):
        return f"{pcfg.api_key_env} is not set"
    if pcfg.uses_entra(env) and not provider_features.entra_sdk_available():
        return (
            f"Microsoft Entra ID needs the Azure SDK (`uv sync --extra azure`, image: `--build-arg EXTRAS=azure`), "
            f"or set {pcfg.api_key_env}"
        )
    return None


def has_credentials(cfg: ModelsConfig, model_id: str, env: Mapping[str, str] | None = None) -> bool:
    """True when the model can be called: see :func:`credentials_problem`."""
    return credentials_problem(cfg, model_id, env) is None


def check_task(
    cfg: ModelsConfig,
    name: str,
    task: TaskConfig,
    *,
    env: Mapping[str, str] | None = None,
    profile: str | None = None,
) -> list[ConfigIssue]:
    env = os.environ if env is None else env
    issues: list[ConfigIssue] = []
    for model_id in task.candidates:
        provider, _ = split_model_id(model_id)
        if provider not in cfg.providers:
            issues.append(ConfigIssue("error", f"unknown provider {provider!r}", name, model_id, profile))
            continue
        spec = cfg.spec_for(model_id)
        if spec is None:
            issues.append(
                ConfigIssue(
                    "error",
                    "model is not in the catalog (config/models.yaml: models)",
                    name,
                    model_id,
                    profile,
                )
            )
            continue
        missing = task.requires - spec.caps
        if missing:
            issues.append(
                ConfigIssue(
                    "error",
                    f"model lacks required capabilities: {sorted(missing)}",
                    name,
                    model_id,
                    profile,
                )
            )
        if problem := credentials_problem(cfg, model_id, env):
            issues.append(ConfigIssue("warning", problem, name, model_id, profile))
    return issues


def validate_models_config(
    cfg: ModelsConfig,
    *,
    profile: str | None = None,
    overrides: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    include_all_profiles: bool = False,
) -> list[ConfigIssue]:
    """Validate the effective configuration (and optionally every named profile)."""
    allowed = get_agentkit_settings().allowed_providers
    issues: list[ConfigIssue] = []
    missing_tasks = [t for t in declared_tasks() if t not in cfg.tasks]
    for t in missing_tasks:
        issues.append(ConfigIssue("error", "task is used by the code but missing from config", t))

    profiles: list[str | None] = [profile]
    if include_all_profiles:
        profiles += [p for p in cfg.profiles if p != profile]
    for prof in profiles:
        try:
            tasks = cfg.effective_tasks(prof, overrides if prof == profile else None, env)
        except ConfigError as exc:
            issues.append(ConfigIssue("error", str(exc), profile=prof))
            continue
        for name, task in tasks.items():
            found = check_task(cfg, name, task, env=env, profile=prof)
            if prof == profile:  # MODEL_PROVIDERS binds the configuration in use, not every named profile
                found += provider_issues(name, task, allowed, prof)
            # Missing keys in non-active profiles are noise; keep only their errors.
            issues += [i for i in found if prof == profile or i.level == "error"]
    return _dedupe(issues)


def provider_issues(
    name: str, task: TaskConfig, allowed: frozenset[str] | None, profile: str | None
) -> list[ConfigIssue]:
    """An error for every candidate of a provider ``MODEL_PROVIDERS`` does not allow."""
    if allowed is None:
        return []
    return [
        ConfigIssue("error", not_allowed_message(split_model_id(m)[0], allowed), name, m, profile)
        for m in task.candidates
        if split_model_id(m)[0] not in allowed
    ]


def not_allowed_message(provider: str, allowed: frozenset[str]) -> str:
    return f"provider {provider!r} is not allowed (MODEL_PROVIDERS={','.join(sorted(allowed))})"


def errors(issues: list[ConfigIssue]) -> list[ConfigIssue]:
    return [i for i in issues if i.level == "error"]


def assert_valid(cfg: ModelsConfig, **kwargs: object) -> list[ConfigIssue]:
    """Raise ``ConfigError`` listing every error; return the warnings."""
    issues = validate_models_config(cfg, **kwargs)  # type: ignore[arg-type]
    errs = errors(issues)
    if errs:
        lines = "; ".join(
            f"[{i.profile or 'default'}] {i.task or '-'} / {i.model or '-'}: {i.message}" for i in errs
        )
        raise ConfigError(f"invalid model configuration: {lines}")
    return issues


def _dedupe(issues: list[ConfigIssue]) -> list[ConfigIssue]:
    seen: set[ConfigIssue] = set()
    out: list[ConfigIssue] = []
    for i in issues:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out
