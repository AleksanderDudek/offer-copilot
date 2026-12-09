"""Weekly activity: commits, how many an agent co-authored, and how many of the lines added were tests."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC
from pathlib import PurePosixPath

from agentkit.sdlc.git import Commit

AI_PATTERNS = ("claude", "copilot", "codex", "cursor")
TEST_PREFIXES = ("tests/", "web/e2e/")
CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".sql", ".tf"})
_TEST_NAME = re.compile(r"^(test_.*\.py|.*_test\.py|.*\.(test|spec|e2e)\.tsx?)$")


@dataclass(frozen=True)
class Week:
    week: str  # ISO week, e.g. 2026-W50
    commits: int
    agent_assisted: int
    code_lines: int
    test_lines: int

    @property
    def agent_share(self) -> float | None:
        return round(self.agent_assisted / self.commits, 4) if self.commits else None

    @property
    def test_share(self) -> float | None:
        """Lines added in tests over all code lines added (tests included)."""
        total = self.code_lines + self.test_lines
        return round(self.test_lines / total, 4) if total else None


def agent_assisted(commit: Commit, patterns: tuple[str, ...] = AI_PATTERNS) -> bool:
    """A ``Co-Authored-By`` trailer naming an agent. It marks the commit as made with one, not who wrote which line."""
    return any(p.lower() in value.lower() for value in commit.trailer("Co-Authored-By") for p in patterns)


def is_test(path: str, test_prefixes: tuple[str, ...] = TEST_PREFIXES) -> bool:
    return path.startswith(test_prefixes) or bool(_TEST_NAME.match(PurePosixPath(path).name))


def is_code(path: str) -> bool:
    return PurePosixPath(path).suffix in CODE_SUFFIXES


def iso_week(commit: Commit) -> str:
    """The ISO week of the commit's UTC date (``Commit.committed`` is in UTC)."""
    year, week, _ = commit.committed.astimezone(UTC).isocalendar()
    return f"{year}-W{week:02d}"


def weekly(
    commits: list[Commit],
    ai_patterns: tuple[str, ...] = AI_PATTERNS,
    test_prefixes: tuple[str, ...] = TEST_PREFIXES,
) -> list[Week]:
    """One row per ISO week that has commits, oldest first. Merge commits are skipped: their lines were counted in
    the commits they bring in."""
    rows: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for c in commits:
        if c.merge:
            continue
        row = rows[iso_week(c)]
        row[0] += 1
        row[1] += agent_assisted(c, ai_patterns)
        for f in c.files:
            if is_code(f.path):
                row[3 if is_test(f.path, test_prefixes) else 2] += f.added
    return [Week(week, *values) for week, values in sorted(rows.items())]
