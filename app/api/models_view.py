"""Read-only view of the effective model configuration (``GET /models``, ``/health``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agentkit.llm.capabilities import validate_models_config
from agentkit.llm.config import ConfigError, get_models_config
from agentkit.llm.registry import resolve_profile


def models_view(profile: str | None = None, overrides: Mapping[str, str] | None = None) -> dict[str, Any]:
    cfg = get_models_config()
    active = resolve_profile(profile)
    try:
        tasks = cfg.effective_tasks(active, overrides)
    except ConfigError as exc:
        return {
            "profile": active,
            "error": str(exc),
            "tasks": {},
            "issues": [],
            "profiles": sorted(cfg.profiles),
        }
    out: dict[str, Any] = {}
    for name, t in tasks.items():
        spec = cfg.spec_for(t.model)
        out[name] = {
            "model": t.model,
            "fallbacks": list(t.fallbacks),
            "requires": sorted(t.requires),
            "caps": sorted(spec.caps) if spec else None,
            "price_in": spec.price_in if spec else None,
            "price_out": spec.price_out if spec else None,
            # what is actually sent (capability-gated)
            "temperature": t.temperature if spec and "temperature" in spec.caps else None,
            "effort": t.effort if spec and "effort" in spec.caps else None,
            "max_tokens": t.max_tokens,
            "timeout_s": t.timeout_s,
        }
    issues = validate_models_config(cfg, profile=active, overrides=overrides)
    return {
        "profile": active or "default",
        "profiles": sorted(cfg.profiles),
        "tasks": out,
        "embeddings": cfg.embeddings.model,
        "issues": [i.as_dict() for i in issues],
        "valid": not any(i.level == "error" for i in issues),
    }
