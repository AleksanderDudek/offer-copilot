"""``agentkit.sdlc`` reads the history (specs/016 AC2): commits with their trailers and lines per file, and weekly
activity — commits, the agent-assisted share, test lines against code lines."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from agentkit.sdlc import read_commits, weekly, window
from agentkit.sdlc.git import FileChange, is_shallow
from tests.sdlc_repo import AGENT, Repo

PATTERNS = ("claude", "copilot", "codex", "cursor")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path)


def test_commits_carry_subject_trailers_and_lines(repo: Repo) -> None:
    subject = 'feat: "quoted" | piped — zażółć — spec 016 T1'
    repo.commit(
        f"{subject}\n\nBody line.\n\n{AGENT}\nReview-Accepted: 3",
        "2026-12-07T10:00:00+00:00",
        {"app/a.py": "x = 1\ny = 2\n", "tests/test_a.py": "def test(): ...\n"},
    )
    (c,) = read_commits(repo.root)
    assert c.subject == subject and not c.merge
    assert c.trailer("co-authored-by") == ["Claude Opus 5.5 <noreply@anthropic.com>"]
    assert c.trailer("Review-Accepted") == ["3"] and c.trailer("Review-Rejected") == []
    assert {(f.path, f.added, f.deleted) for f in c.files} == {("app/a.py", 2, 0), ("tests/test_a.py", 1, 0)}
    assert c.committed.isoformat() == "2026-12-07T10:00:00+00:00"


def test_the_window_and_order_follow_the_commit_date(repo: Repo) -> None:
    repo.commit("one", "2026-11-30T09:00:00+00:00", {"a.py": "1\n"})
    repo.commit("two", "2026-12-02T09:00:00+00:00", {"a.py": "2\n"})
    repo.commit("three", "2026-12-09T09:00:00+00:00", {"a.py": "3\n"})
    assert [c.subject for c in read_commits(repo.root)] == ["one", "two", "three"]
    inside = read_commits(repo.root, since=date(2026, 12, 1), until=date(2026, 12, 8))
    assert [c.subject for c in inside] == ["two"]


def test_the_window_and_weeks_are_utc_whatever_the_time_zone(
    repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "Asia/Tokyo")  # 08:30 on Monday there; git and Python must not use it
    time.tzset()
    try:
        # 01:30 on Monday 7 December at +02:00 is 23:30 on Sunday 6 December in UTC: ISO week 49, not 50
        repo.commit(f"feat: late\n\n{AGENT}", "2026-12-07T01:30:00+02:00", {"app/a.py": "1\n"})
        (c,) = read_commits(repo.root)
        assert c.committed == datetime(2026, 12, 6, 23, 30, tzinfo=UTC)
        assert [w.week for w in weekly([c], PATTERNS)] == ["2026-W49"]
        assert read_commits(repo.root, until=date(2026, 12, 6)) == [c]
        assert read_commits(repo.root, since=date(2026, 12, 7)) == []
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_the_window_is_half_open_in_utc() -> None:
    start, end = window(date(2026, 12, 1), date(2026, 12, 7))
    assert start == datetime(2026, 12, 1, tzinfo=UTC) and end == datetime(2026, 12, 8, tzinfo=UTC)
    assert window(None, date(2026, 12, 7))[0] is None


def test_custom_ai_patterns_replace_the_defaults(repo: Repo) -> None:
    repo.commit("feat: a\n\nCo-Authored-By: Aider <aider@example.com>", "2026-12-07T09:00:00+00:00")
    repo.commit(f"feat: b\n\n{AGENT}", "2026-12-07T10:00:00+00:00")
    commits = read_commits(repo.root)
    assert weekly(commits, PATTERNS)[0].agent_assisted == 1  # Claude only
    assert weekly(commits, ("aider",))[0].agent_assisted == 1  # Aider only: the patterns replace the defaults
    assert weekly(commits, ("aider", "claude"))[0].agent_assisted == 2


def test_weeks_count_agent_assisted_commits_and_test_lines(repo: Repo) -> None:
    repo.commit(f"feat: a\n\n{AGENT}", "2026-11-30T09:00:00+00:00", {"app/a.py": "1\n2\n3\n"})
    repo.commit("fix: b", "2026-12-01T09:00:00+00:00", {"tests/test_a.py": "1\n"})
    repo.commit(
        "feat: c\n\nCo-Authored-By: GitHub Copilot <copilot@github.com>",
        "2026-12-08T09:00:00+00:00",
        {"web/src/x.ts": "1\n", "web/src/x.test.ts": "1\n2\n", "web/e2e/flow.e2e.ts": "1\n"},
    )
    weeks = weekly(read_commits(repo.root), PATTERNS)
    assert [w.week for w in weeks] == ["2026-W49", "2026-W50"]
    first, second = weeks
    assert (first.commits, first.agent_assisted, first.code_lines, first.test_lines) == (2, 1, 3, 1)
    assert first.agent_share == 0.5 and first.test_share == 0.25
    assert (second.commits, second.agent_assisted, second.code_lines, second.test_lines) == (1, 1, 1, 3)


def test_merges_and_non_code_files_are_not_counted(repo: Repo) -> None:
    repo.commit("base", "2026-12-07T09:00:00+00:00", {"app/a.py": "1\n"})
    repo.git("checkout", "-q", "-b", "side")
    repo.commit("side work", "2026-12-07T10:00:00+00:00", {"docs/notes.md": "text\n", "app/b.py": "1\n"})
    repo.git("checkout", "-q", "main")
    repo.commit("main work", "2026-12-07T11:00:00+00:00", {"config/x.yaml": "a: 1\n"})
    repo.git("merge", "-q", "--no-ff", "side", "-m", "merge side", when="2026-12-07T12:00:00+00:00")
    commits = read_commits(repo.root)
    assert [c.merge for c in commits] == [False, False, False, True]
    (week,) = weekly(commits, PATTERNS)
    assert week.commits == 3  # the merge is not work of its own
    assert (week.code_lines, week.test_lines) == (2, 0)  # Markdown and YAML are not code


def test_an_empty_history_gives_no_weeks(repo: Repo) -> None:
    assert read_commits(repo.root) == [] and weekly([], PATTERNS) == []


def test_a_shallow_clone_is_detected(repo: Repo, tmp_path: Path) -> None:
    repo.commit("one", "2026-12-01T09:00:00+00:00", {"a.py": "1\n"})
    repo.commit("two", "2026-12-02T09:00:00+00:00", {"a.py": "2\n"})
    full, shallow = tmp_path / "full", tmp_path / "shallow"
    Repo.clone(f"file://{repo.root}", full)
    Repo.clone(f"file://{repo.root}", shallow, "--depth", "1")
    assert not is_shallow(repo.root) and not is_shallow(full)
    assert is_shallow(shallow) and len(read_commits(shallow)) == 1  # what a shallow history looks like


def test_a_path_with_non_ascii_letters_keeps_its_name(repo: Repo) -> None:
    """git quotes such a path as octal escapes by default (``"tests/za\\305\\274..."``): the suffix would be lost."""
    repo.commit("test: Polish names", "2026-12-01T10:00:00+00:00", {"tests/test_zażółć.py": "a\nb\n"})
    (commit,) = read_commits(repo.root)
    assert commit.files == (FileChange("tests/test_zażółć.py", 2, 0),)
