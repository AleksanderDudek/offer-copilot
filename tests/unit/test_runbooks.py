"""specs/012 AC8: the runbooks cover the four symptoms, and every signal they name (alert, metric, event, log line,
config key, setting, API response field, per-task model key) still exists, so a rename in the code fails here instead
of misleading someone on call."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest
import yaml

from agentkit.llm.config import TaskConfig
from app.config import ROOT, Settings

RUNBOOKS = ROOT / "docs" / "runbooks"
PAGES = ["slow-run.md", "provider-errors.md", "mcp-errors.md", "run-backlog.md"]
SIGNAL = re.compile(r"`(alert|metric|event|log|config|setting|field|task): ([^`]+)`")


@cache
def python_sources(*dirs: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8") for d in dirs for p in (ROOT / d).rglob("*.py"))


def yaml_file(name: str) -> Any:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8"))


def exists(kind: str, value: str) -> bool:
    if kind == "alert":
        return value in {r["name"] for r in yaml_file("config/alerts.yaml")["rules"]}
    if kind == "metric":
        return f'"{value}"' in (ROOT / "app" / "services" / "metrics.py").read_text(encoding="utf-8")
    if kind == "event":
        return f'"{value}"' in python_sources("app", "agentkit")
    if kind == "log":
        return f'"{value}"' in python_sources("app", "agentkit", "mcp_servers")
    if kind == "config":
        file, _, dotted = value.partition("#")
        node: Any = yaml_file(file)
        for key in dotted.split("."):
            if not isinstance(node, dict) or key not in node:
                return False
            node = node[key]
        return True
    if kind == "setting":
        provider_envs = {
            env
            for p in yaml_file("config/models.yaml")["providers"].values()
            for env in (p.get("api_key_env"), p.get("base_url_env"))
            if env
        }
        return value.lower() in Settings.model_fields or value in provider_envs
    if kind == "field":  # every part of the dotted path is a key the API writes
        sources = python_sources("app")
        return all(f'"{part}"' in sources for part in value.split("."))
    if kind == "task":
        return value in TaskConfig.model_fields
    raise AssertionError(f"unknown signal kind {kind!r}")


def signals(page: Path) -> list[tuple[str, str]]:
    """Named signals; ``<name>`` placeholders (the README's table of kinds) are not signals."""
    return [(k, v) for k, v in SIGNAL.findall(page.read_text(encoding="utf-8")) if "<" not in v]


def test_the_index_links_every_runbook() -> None:
    index = (RUNBOOKS / "README.md").read_text(encoding="utf-8")
    for page in PAGES:
        assert f"]({page})" in index, page
    assert sorted(p.name for p in RUNBOOKS.glob("*.md")) == sorted([*PAGES, "README.md"])


@pytest.mark.parametrize("page", PAGES)
def test_each_runbook_goes_from_symptom_to_fix(page: str) -> None:
    text = (RUNBOOKS / page).read_text(encoding="utf-8")
    for section in ("## Symptoms", "## Where to look", "## Fixes"):
        assert section in text, f"{page}: no {section!r}"
    kinds = {kind for kind, _ in signals(RUNBOOKS / page)}
    assert len(signals(RUNBOOKS / page)) >= 5 and len(kinds) >= 3, f"{page} names too few signals"


@pytest.mark.parametrize("page", ["README.md", *PAGES])
def test_every_signal_a_runbook_names_exists(page: str) -> None:
    missing = [f"{kind}: {value}" for kind, value in signals(RUNBOOKS / page) if not exists(kind, value)]
    assert not missing, f"{page} names signals that do not exist: {missing}"


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("alert", "no_such_alert"),
        ("metric", "no_such_metric"),
        ("event", "no_such_event"),
        ("log", "no such log line"),
        ("config", "config/models.yaml#tasks.no_such_task"),
        ("setting", "NO_SUCH_SETTING"),
        ("field", "runs.no_such_field"),
        ("task", "no_such_key"),
    ],
)
def test_the_check_catches_a_renamed_signal(kind: str, value: str) -> None:
    assert not exists(kind, value)
