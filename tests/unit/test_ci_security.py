"""specs/013 (OWASP LLM03, supply chain): CI installs only what the lock files pin and scans the code, the history,
the dependencies and the image on every push, and a failed scan fails the build; checkouts keep no credentials; the
image runs as a non-root user and carries no personal data. A step dropped, disarmed or commented out fails here, so
the OWASP map's claims stay true."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.config import ROOT

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
# trivy runs from one image pinned by digest; deploy.yml names it, ci.yml uses the same reference
TRIVY = yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text())["env"]["TRIVY_IMAGE"]
EXPECTED = {
    "locked Python install": "uv sync --frozen",
    "locked web install": "pnpm install --frozen-lockfile",
    "known vulnerabilities in the locked dependencies": "pip-audit -r requirements.audit.txt",
    "Python SAST": "bandit",
    "secrets in the history": "gitleaks",
    "dependencies, misconfiguration and secrets in the tree": f"{TRIVY} fs --scanners vuln,misconfig,secret",
    "the built image": f"{TRIVY} image",
    "SBOM": "syft",
}


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def live_steps(workflow: dict[str, Any]) -> list[tuple[str, str]]:
    """(job, command text) for every step that always runs and fails the job when its command fails: no
    ``continue-on-error`` or ``if:`` on the step or its job, comment lines and ``|| true`` tails removed."""
    out = []
    for name, job in workflow["jobs"].items():
        if job.get("continue-on-error") or "if" in job:
            continue
        for step in job.get("steps", []):
            if step.get("continue-on-error") or "if" in step or "run" not in step:
                continue
            lines = [ln for ln in step["run"].splitlines() if not ln.lstrip().startswith("#")]
            out.append((name, "\n".join(re.sub(r"\|\|\s*(?:true\b|:).*", "", ln) for ln in lines)))
    return out


def test_ci_audits_and_scans_the_build() -> None:
    steps = live_steps(load(ROOT / ".github" / "workflows" / "ci.yml"))
    runs = "\n".join(cmd for _, cmd in steps)
    missing = [what for what, command in EXPECTED.items() if command not in runs]
    assert not missing, f"ci.yml no longer runs (or no longer fails on): {missing}"
    trivy = [cmd for _, cmd in steps if "trivy" in cmd]
    assert trivy and all("--exit-code 1" in cmd for cmd in trivy), "a trivy finding must fail the build"


def test_the_guard_sees_a_disarmed_step() -> None:
    disarmed = {
        "jobs": {
            "a": {"steps": [{"run": "bandit -r app", "continue-on-error": True}]},
            "b": {"steps": [{"run": "# gitleaks git /repo"}]},
            "c": {"if": "false", "steps": [{"run": "syft dir:/src"}]},
            "d": {"steps": [{"run": "uvx pip-audit -r requirements.audit.txt || true"}]},
            "e": {"steps": [{"run": "trivy image x --exit-code 1 || :"}]},
        }
    }
    runs = "\n".join(cmd for _, cmd in live_steps(disarmed))
    assert "bandit" not in runs and "gitleaks" not in runs and "syft" not in runs
    assert "pip-audit -r requirements.audit.txt" in runs and "|| true" not in runs
    assert "trivy image x --exit-code 1" in runs and "|| :" not in runs


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_checkouts_keep_no_credentials(path: Path) -> None:
    """A later step (a script, an action, a dependency's install hook) cannot push with the job's token."""
    for name, job in load(path)["jobs"].items():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert (step.get("with") or {}).get("persist-credentials") is False, f"{path.name}: {name}"


def final_stage(dockerfile: str) -> list[str]:
    lines = [ln.strip() for ln in dockerfile.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    starts = [i for i, ln in enumerate(lines) if ln.upper().startswith("FROM ")]
    return lines[starts[-1] :]


def test_the_image_installs_from_locks_and_runs_as_a_user() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    installs = [line for line in dockerfile.splitlines() if "uv sync" in line or "pnpm install" in line]
    assert len(installs) >= 3
    unlocked = [line for line in installs if "--frozen" not in line]
    assert not unlocked, f"installs that do not follow the lock file: {unlocked}"
    loose = re.findall(
        r"^.*\b(?:pip install|uv pip install|npm i|npm install|pnpm add|yarn add)\b.*$", dockerfile, re.M
    )
    assert not loose, f"installs outside the lock files: {loose}"
    users = [ln.split()[1] for ln in final_stage(dockerfile) if ln.upper().startswith("USER ")]
    assert users, "the final stage must switch to a user"
    user, _, group = users[-1].partition(":")
    assert user not in {"root", "0"} and group not in {"root", "0"}, "the final stage must not run as root"
    assert "--chown=root:root /web/out" in dockerfile, "the web export stays read-only to the app"


def test_the_image_leaves_personal_data_out() -> None:
    """Everything .gitignore keeps out of the repository as personal or private data stays out of the image too:
    an image built from a working tree (compose, kind) would otherwise carry uploads and private eval cases."""
    ignored = [
        ln.strip().rstrip("/")
        for ln in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith(("#", "!"))
    ]
    sensitive = [p for p in ignored if re.search(r"(^|/)(data|private|results)(/|$)|\.env", p)]
    assert {"data/profile", "data/uploads", "evals/golden/private", "evals/results/private"} <= set(sensitive)
    docker = {
        ln.strip().rstrip("/").removeprefix("**/")
        for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#")
    }
    missing = [p for p in sensitive if p.removeprefix("**/") not in docker]
    assert not missing, f".dockerignore lets these into the image: {missing}"


def test_the_runtime_image_does_not_ship_uv() -> None:
    """uv installs the locked dependencies and is not needed to run: it is mounted for the two `uv sync` steps only,
    so a flaw in its own code (CVE-2026-115905 in its zip crate, CRITICAL) is not shipped in the image."""
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert re.search(r"^FROM ghcr\.io/astral-sh/uv:\d+\.\d+\.\d+ AS uv$", dockerfile, re.M)
    assert not re.search(r"^COPY\b.*--from=\S*uv\b", dockerfile, re.M), "uv is copied into the image"
    mounts = re.findall(r"^RUN --mount=from=uv,source=/uv,target=/bin/uv \\$", dockerfile, re.M)
    assert len(mounts) == len(re.findall(r"^\s*uv sync ", dockerfile, re.M)) == 2
