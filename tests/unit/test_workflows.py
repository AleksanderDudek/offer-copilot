"""GitHub workflows: the token is read-only unless a job says otherwise, and third-party actions run a pinned
commit, not a tag their owner can move (specs/011 review)."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.config import ROOT

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PINNED = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_job_has_explicit_token_permissions(path: Path) -> None:
    workflow = load(path)
    for name, job in workflow["jobs"].items():
        assert "permissions" in workflow or "permissions" in job, f"{path.name}:{name} gets the default token"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_third_party_actions_are_pinned_to_a_commit(path: Path) -> None:
    for step in steps(load(path)):
        uses = step.get("uses", "")
        if uses and not uses.startswith(("actions/", "./", "docker://")):
            assert PINNED.match(uses), f"{path.name}: {uses} is not pinned to a commit"


def test_the_pr_gate_runs_and_requires_the_golden_smoke_subset() -> None:
    """specs/012 AC1: eval-gate.yml runs exactly the ids of evals/baseline/golden-smoke.json on its profile."""
    smoke = json.loads((ROOT / "evals" / "baseline" / "golden-smoke.json").read_text(encoding="utf-8"))
    workflow = load(ROOT / ".github" / "workflows" / "eval-gate.yml")
    script = "\n".join(step.get("run", "") for step in steps(workflow))
    command = next(line for line in script.replace("\\\n", " ").splitlines() if "run_evals.py" in line)
    args = shlex.split(command)
    only = sorted(args[i + 1] for i, a in enumerate(args) if a == "--only")
    assert only == smoke["where"]["meta.only"]
    assert args[args.index("--profile") + 1] == smoke["where"]["meta.profile"]
    assert "--max-cost" in args
    assert "golden-smoke" in script and ',golden"' not in script
