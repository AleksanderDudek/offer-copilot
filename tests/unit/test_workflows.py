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


def test_evals_run_nightly_with_defaults_and_a_guarded_golden_step() -> None:
    """specs/012 AC9: schedule; keyless evals always; the golden set only with the key (a warning otherwise), at a
    default spend cap; a load smoke; no private results uploaded."""
    workflow = load(ROOT / ".github" / "workflows" / "evals.yml")
    triggers = workflow.get("on") or workflow.get(True)  # YAML 1.1 reads a bare `on` as True
    assert triggers["schedule"][0]["cron"].split()[:2] != ["*", "*"]
    assert "workflow_dispatch" in triggers
    env = workflow["env"]
    assert env["MAX_COST"] == "${{ inputs.max_cost || '3' }}"  # a scheduled run has no inputs
    assert env["PROFILE"] == "${{ inputs.profile || 'cheap' }}"
    jobs = workflow["jobs"]
    assert set(jobs) == {"offline", "golden", "load-smoke"}

    offline = "\n".join(s.get("run", "") for s in jobs["offline"]["steps"])
    for command in ("rag_ablation.py --mode retrieval", "injection_eval.py", "chunking_experiment.py"):
        assert command in offline
    assert "secrets." not in str(jobs["offline"])

    golden = jobs["golden"]["steps"]
    keyed = [s for s in golden if "secrets.ANTHROPIC_API_KEY" in str(s.get("env", {}))]
    assert keyed and all(
        s.get("id") == "key" or "steps.key.outputs.present == 'true'" in s.get("if", "") for s in keyed
    ), "a step that gets the key runs only when it is set"
    assert any("::warning::" in s.get("run", "") and "!= 'true'" in s.get("if", "") for s in golden)
    named = {s.get("name"): s for s in golden}
    assert named["Golden set (real models)"].get("continue-on-error") is True, "a report, not a gate"
    assert "!cancelled()" in named["Pipeline ablation (real models)"]["if"], (
        "runs even when the golden set missed"
    )
    golden_runs = "\n".join(s.get("run", "") for s in golden)
    assert '--max-cost "$MAX_COST"' in golden_runs and "--extractor rules" in golden_runs
    assert "secrets." not in str(workflow.get("env", {})), "no key at workflow level"

    load_runs = "\n".join(s.get("run", "") for s in jobs["load-smoke"]["steps"])
    assert "e2e_server.py --load" in load_runs and "loadtest/run.sh runs" in load_runs
    assert "::add-mask::" in load_runs

    for job in jobs.values():
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False
            path = str((step.get("with") or {}).get("path", ""))
            assert "private" not in path and "evals/results/\n" not in path + "\n", path


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_input_or_event_text_is_spliced_into_a_shell_command(path: Path) -> None:
    for step in steps(load(path)):
        assert not re.search(r"\$\{\{\s*(inputs|github\.event)\.", step.get("run", "")), (
            path.name,
            step.get("run"),
        )
