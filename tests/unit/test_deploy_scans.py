"""specs/014 AC11: every check the deploy scans skip carries its reason, in the file that skips it.

The Terraform module's inline `#checkov:skip=ID:reason` comments are checked in test_terraform_contract.py.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
TRIVYIGNORE = ROOT / "deploy" / ".trivyignore"
CHECKOV = ROOT / "deploy" / ".checkov.yaml"
MIN_REASON = 40


def reasons(text: str, entry: re.Pattern[str]) -> dict[str, str]:
    """Each entry with the comment block right above it; a blank line or any other line ends a block, and
    consecutive entries share one."""
    found: dict[str, str] = {}
    block: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            block.append(stripped.lstrip("# "))
        elif match := entry.fullmatch(stripped):
            found[match.group(1)] = " ".join(block)
        else:
            block = []
    return found


def test_every_trivy_ignore_has_a_reason() -> None:
    text = TRIVYIGNORE.read_text(encoding="utf-8")
    entries = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    found = reasons(text, re.compile(r"((?:KSV|AVD-[A-Z]+)-[0-9]+)"))
    assert entries and sorted(found) == sorted(entries), "only check ids, one per line"
    for check, reason in found.items():
        assert len(reason) >= MIN_REASON, f"{check} has no reason"


def test_every_checkov_skip_has_a_reason() -> None:
    text = CHECKOV.read_text(encoding="utf-8")
    config = yaml.safe_load(text)
    found = reasons(text, re.compile(r"- (CKV2?_[A-Z0-9]+_[0-9]+)"))
    assert config["skip-check"] and sorted(found) == sorted(config["skip-check"])
    for check, reason in found.items():
        assert len(reason) >= MIN_REASON, f"{check} has no reason"


def test_checkov_scans_the_chart_and_the_terraform_module() -> None:
    config = yaml.safe_load(CHECKOV.read_text(encoding="utf-8"))
    assert {"helm", "terraform"} <= set(config["framework"])
    assert "deploy/helm/schemas" in config["skip-path"]


IMAGE_IGNORE = ROOT / "deploy" / "trivyignore-image.yaml"
WORKFLOWS = ROOT / ".github" / "workflows"


def run_lines(workflow: str, needle: str) -> list[str]:
    """The `run` text of every step in a workflow whose command contains ``needle``."""
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
    runs = (step.get("run", "") for job in jobs.values() for step in job.get("steps", []))
    return [" ".join(run.split()) for run in runs if needle in run]


def test_every_image_scan_ignore_names_its_paths_and_reason() -> None:
    """A waived image finding is scoped to the files it was seen in: the same rule elsewhere in the image still
    fails the scan."""
    ignores = yaml.safe_load(IMAGE_IGNORE.read_text(encoding="utf-8"))
    entries = [e for kind in ignores.values() for e in kind]
    assert entries
    for entry in entries:
        assert entry.get("paths"), f"{entry['id']} applies to the whole image"
        for path in entry["paths"]:
            # a secret finding's path in an image is absolute; a pattern without the / silently matches nothing
            assert path.startswith("/app/.venv/lib/") and path.rstrip("/*").count("/") >= 6, path
        assert len(entry.get("statement", "")) >= MIN_REASON, f"{entry['id']} has no reason"


def test_every_trivy_scan_reads_its_ignore_file() -> None:
    """The tree scan in CI applies the same accepted findings as the deploy config scan, and both image scans
    (the CI build and the image pushed to staging) apply the image list."""
    (tree,) = run_lines("ci.yml", " fs --scanners")
    assert "--ignorefile /src/deploy/.trivyignore " in tree
    images = [r for w in ("ci.yml", "deploy.yml") for r in run_lines(w, "trivy") if " image " in r]
    assert len(images) == 2
    for scan in images:
        assert '-v "$PWD/deploy/trivyignore-image.yaml:/trivyignore.yaml:ro"' in scan
        assert "--ignorefile /trivyignore.yaml" in scan
