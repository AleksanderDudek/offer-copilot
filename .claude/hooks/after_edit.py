#!/usr/bin/env python3
"""PostToolUse hook (Edit|Write|MultiEdit): format the edited Python file and run its fast unit tests;
remind about the eval-gate after prompt or model-config changes. Feedback goes back to Claude as context."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])
EVAL_PATHS = ("prompts/", "config/models.yaml", "config/prompts.yaml", "app/graph/", "retrieval/")
TEST_TIMEOUT_S = 90


def related_tests(rel: str, root: Path = ROOT) -> list[str]:
    """Unit tests that import the edited module (or the test file itself)."""
    if rel.startswith("tests/unit/") and Path(rel).name.startswith("test_"):
        return [rel]
    if not rel.endswith(".py") or rel.startswith("tests/"):
        return []
    module = rel[:-3].replace("/", ".").removesuffix(".__init__")
    pattern = re.compile(rf"\b(from|import)\s+{re.escape(module)}\b")
    out = []
    for test in sorted((root / "tests" / "unit").glob("test_*.py")):
        if pattern.search(test.read_text(encoding="utf-8", errors="ignore")):
            out.append(str(test.relative_to(root)))
    return out[:3]


def context(message: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": message}}))


def run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    return subprocess.run(  # noqa: S603 - fixed argv built in this file
        cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout, env=env, check=False
    )


def main() -> int:
    data = json.load(sys.stdin)
    path = (data.get("tool_input") or {}).get("file_path") or ""
    if not path:
        return 0
    try:
        rel = str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return 0  # outside the project
    notes: list[str] = []
    if rel.startswith(EVAL_PATHS):
        notes.append(
            f"{rel} affects model behaviour: run the `run-evals` skill (or /eval-diff) before committing; "
            "the eval-gate will check it on the PR."
        )
    if rel.endswith(".py") and (ROOT / rel).exists():
        run(["uv", "run", "--quiet", "ruff", "format", rel])
        lint = run(["uv", "run", "--quiet", "ruff", "check", "--fix", rel])
        if lint.returncode:
            notes.append("ruff:\n" + lint.stdout[-1500:])
        tests = related_tests(rel)
        if tests:
            try:
                res = run(
                    ["uv", "run", "--quiet", "pytest", "-q", "-x", "-p", "no:cacheprovider", *tests],
                    TEST_TIMEOUT_S,
                )
                if res.returncode not in (0, 5):
                    notes.append(f"related unit tests failed ({' '.join(tests)}):\n" + res.stdout[-2000:])
            except subprocess.TimeoutExpired:
                notes.append(f"related unit tests timed out after {TEST_TIMEOUT_S}s: {' '.join(tests)}")
    if notes:
        context("\n\n".join(notes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
