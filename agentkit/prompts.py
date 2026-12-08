"""Versioned prompt library.

Layout: ``<prompts_dir>/<name>/<version>.md`` with YAML front matter (``version``, ``author``, ``model``,
``changelog``), optionally ``<version>.<provider>.md`` for a provider-specific variant. The active version
of each prompt comes from ``prompts.yaml`` (``active: {name: version}``); a prompt not listed there uses its
highest version. Repo files are the source of truth; ``scripts/sync_prompts.py`` publishes them to Langfuse.

Every prompt loaded while a model call is being prepared is recorded (``name@version``) so usage records and
traces show exactly which prompt produced an answer (see :func:`capture_prompts`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_VERSION = re.compile(r"^v(\d+)(?:\.(\d+))?$")


class PromptNotFoundError(FileNotFoundError):
    pass


@dataclass(frozen=True)
class Prompt:
    name: str
    version: str
    text: str
    meta: Mapping[str, Any] = field(default_factory=dict)
    provider: str | None = None  # set when a provider-specific variant was chosen

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}" + (f"+{self.provider}" if self.provider else "")


def parse_prompt_file(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_text(encoding="utf-8")
    m = _FRONT.match(raw)
    if not m:
        return {}, raw.strip()
    meta = yaml.safe_load(m.group(1)) or {}
    if not isinstance(meta, dict):
        raise ValueError(f"{path}: front matter must be a mapping")
    return meta, raw[m.end() :].strip()


def _version_key(v: str) -> tuple[int, int]:
    m = _VERSION.match(v)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (-1, -1)


class PromptLibrary:
    def __init__(self, root: Path, active: Mapping[str, str] | None = None) -> None:
        self.root = root
        self.active = dict(active or {})
        self._cache: dict[tuple[str, str, str | None], Prompt] = {}

    @classmethod
    def from_config(cls, root: Path, config_path: Path | None) -> PromptLibrary:
        active: dict[str, str] = {}
        if config_path is not None and config_path.exists():
            data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            active = {str(k): str(v) for k, v in (data.get("active") or {}).items()}
        return cls(root, active)

    def names(self) -> list[str]:
        return sorted(p.name for p in self.root.iterdir() if p.is_dir() and not p.name.startswith((".", "_")))

    def versions(self, name: str) -> list[str]:
        folder = self.root / name
        if not folder.is_dir():
            raise PromptNotFoundError(f"no prompt named {name!r} in {self.root}")
        found = {p.name.split(".")[0] for p in folder.glob("v*.md")}
        return sorted((v for v in found if _VERSION.match(v)), key=_version_key)

    def active_version(self, name: str) -> str:
        if name in self.active:
            return self.active[name]
        versions = self.versions(name)
        if not versions:
            raise PromptNotFoundError(f"prompt {name!r} has no versions")
        return versions[-1]

    def get(self, name: str, provider: str | None = None, version: str | None = None) -> Prompt:
        version = version or self.active_version(name)
        key = (name, version, provider)
        if key in self._cache:
            return self._cache[key]
        folder = self.root / name
        chosen: str | None = None
        if provider:
            variant = folder / f"{version}.{provider}.md"
            if variant.exists():
                path, chosen = variant, provider
            else:
                path = folder / f"{version}.md"
        else:
            path = folder / f"{version}.md"
        if not path.exists():
            raise PromptNotFoundError(f"missing prompt file {name}/{path.name}")
        meta, text = parse_prompt_file(path)
        declared = meta.get("version")
        if declared is not None and str(declared) != version:
            raise ValueError(f"{name}/{path.name}: front matter says version {declared!r}")
        prompt = Prompt(name=name, version=version, text=text, meta=meta, provider=chosen)
        self._cache[key] = prompt
        return prompt


# ---- process-wide library + usage capture -------------------------------------------------------

_captured: ContextVar[list[str] | None] = ContextVar("captured_prompts", default=None)
_override: PromptLibrary | None = None


@lru_cache(maxsize=1)
def _default_library() -> PromptLibrary:
    from agentkit.settings import get_agentkit_settings

    s = get_agentkit_settings()
    return PromptLibrary.from_config(s.prompts_dir, s.prompts_config_path)


def get_library() -> PromptLibrary:
    return _override if _override is not None else _default_library()


def set_library(library: PromptLibrary | None) -> None:
    """Replace the process-wide library (tests); ``None`` restores the configured one."""
    global _override
    _override = library
    _default_library.cache_clear()


@contextmanager
def capture_prompts() -> Iterator[list[str]]:
    """Collect ``name@version`` of every prompt loaded inside the block (one model call)."""
    refs: list[str] = []
    token = _captured.set(refs)
    try:
        yield refs
    finally:
        _captured.reset(token)


def get_prompt(name: str, provider: str | None = None, version: str | None = None) -> Prompt:
    prompt = get_library().get(name, provider, version)
    refs = _captured.get()
    if refs is not None and prompt.ref not in refs:
        refs.append(prompt.ref)
    return prompt


def load_prompt(name: str, provider: str | None = None) -> str:
    """Text of the active version of ``name`` (provider variant if one exists)."""
    return get_prompt(name, provider).text
