"""Prompt files: ``<task>.md``, optionally ``<task>.<provider>.md`` for a provider-specific variant."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=64)
def load_prompt(task: str, provider: str | None = None) -> str:
    if provider:
        variant = PROMPTS_DIR / f"{task}.{provider}.md"
        if variant.exists():
            return variant.read_text(encoding="utf-8").strip()
    path = PROMPTS_DIR / f"{task}.md"
    if not path.exists():
        raise FileNotFoundError(f"missing prompt file {path.name}")
    return path.read_text(encoding="utf-8").strip()
