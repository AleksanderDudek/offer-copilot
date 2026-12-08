"""Agentic SDLC tooling: generated agent rules, spec/ADR scaffolding and the Claude Code hooks."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from app.config import ROOT
from scripts import gen_agent_rules, new_spec


def load_hook(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / ".claude" / "hooks" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generated_rule_files_are_up_to_date() -> None:
    assert gen_agent_rules.main(["--check"]) == 0, "run `uv run python scripts/gen_agent_rules.py`"
    claude = (ROOT / "CLAUDE.md").read_text()
    assert "<untrusted_offer>" in claude and "agentkit.llm" in claude
    for path in (ROOT / "AGENTS.md", ROOT / ".github" / "copilot-instructions.md"):
        assert gen_agent_rules.rules() in path.read_text()


def test_new_spec_and_adr_are_numbered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    specs, adrs = tmp_path / "specs", tmp_path / "adr"
    (specs / "000-template").mkdir(parents=True)
    adrs.mkdir()
    for name in ("requirements.md", "design.md", "tasks.md"):
        (specs / "000-template" / name).write_text("# NNN — <feature name> §<n>")
    (specs / "007-older").mkdir()
    (adrs / "0000-template.md").write_text("# NNNN — <short title of the decision>\nYYYY-MM-DD")
    (adrs / "0003-x.md").write_text("x")
    monkeypatch.setattr(new_spec, "SPECS", specs)
    monkeypatch.setattr(new_spec, "ADRS", adrs)

    created = new_spec.new_spec("Szybka ocena ofert!", section="9.4")
    assert created.name == "008-szybka-ocena-ofert"
    assert (created / "requirements.md").read_text() == "# 008 — Szybka ocena ofert! §9.4"
    adr = new_spec.new_adr("Use Redis")
    assert adr.name == "0004-use-redis" + ".md"
    assert adr.read_text().startswith("# 0004 — Use Redis")


def test_secret_scan_blocks_keys_and_env_files() -> None:
    hook = load_hook("before_bash")
    diff = "\n".join(
        [
            "+++ b/app/x.py",
            "+KEY = 'sk-ant-api03-" + "a" * 40 + "'",
            "+ok = 'sk-not-really'",
            "+++ b/.env",
            "+X=1",
            "+++ b/.env.example",
            "+ANTHROPIC_API_KEY=",
            "+++ b/deploy/key.pem",
            "+-----BEGIN PRIVATE KEY-----",
        ]
    )
    findings = hook.scan(diff)
    assert "app/x.py: looks like a Anthropic API key" in findings
    assert ".env: file must not be committed" in findings
    assert "deploy/key.pem: looks like a private key" in findings
    assert not any(".env.example" in f for f in findings)


def test_secret_hook_ignores_other_commands() -> None:
    payload = json.dumps({"tool_input": {"command": "git status && ls"}})
    res = subprocess.run(
        [sys.executable, str(ROOT / ".claude" / "hooks" / "before_bash.py")],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0


def test_after_edit_finds_related_unit_tests() -> None:
    hook = load_hook("after_edit")
    assert "tests/unit/test_prompts.py" in hook.related_tests("agentkit/prompts.py")
    assert hook.related_tests("tests/unit/test_schemas.py") == ["tests/unit/test_schemas.py"]
    assert hook.related_tests("docs/spec.md") == []
