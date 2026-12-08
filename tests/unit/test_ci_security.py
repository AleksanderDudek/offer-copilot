"""specs/013 (OWASP LLM03, supply chain): CI installs only what the lock files pin and scans the code, the history,
the dependencies and the image on every push; the image runs as a non-root user. A step dropped from ci.yml or the
Dockerfile fails here, so the OWASP map's claims stay true."""

from __future__ import annotations

from typing import Any

import yaml

from app.config import ROOT


def ci_runs() -> str:
    workflow: dict[str, Any] = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    return "\n".join(
        step.get("run", "") for job in workflow["jobs"].values() for step in job.get("steps", [])
    )


def test_ci_audits_and_scans_the_build() -> None:
    runs = ci_runs()
    expected = {
        "locked Python install": "uv sync --frozen",
        "locked web install": "pnpm install --frozen-lockfile",
        "known vulnerabilities in the locked dependencies": "pip-audit -r requirements.audit.txt",
        "Python SAST": "bandit",
        "secrets in the history": "gitleaks",
        "dependencies, misconfiguration and secrets in the tree": "trivy:latest fs --scanners vuln,misconfig,secret",
        "the built image": "trivy:latest image",
        "SBOM": "syft",
    }
    missing = [what for what, command in expected.items() if command not in runs]
    assert not missing, f"ci.yml no longer runs: {missing}"


def test_the_image_installs_from_locks_and_runs_as_a_user() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    installs = [line for line in dockerfile.splitlines() if "uv sync" in line or "pnpm install" in line]
    assert len(installs) >= 3
    unlocked = [line for line in installs if "--frozen" not in line]
    assert not unlocked, f"installs that do not follow the lock file: {unlocked}"
    users = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("USER ")]
    assert users and users[-1] not in {"root", "0"}, "the final stage must not run as root"
    assert "--chown=root:root /web/out" in dockerfile, "the web export stays read-only to the app"
