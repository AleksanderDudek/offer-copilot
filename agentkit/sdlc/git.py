"""The commit history as data: one ``git log`` with control-character separators, so no subject or trailer can be
mistaken for structure, and ``--numstat`` for the lines each commit added and deleted per file."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

_RECORD, _UNIT, _TRAILER = "\x1e", "\x1f", "\x1d"
# hash, parents, committer date, subject, trailers (only real trailers, folded lines joined)
_FORMAT = f"{_RECORD}%H{_UNIT}%P{_UNIT}%cI{_UNIT}%s{_UNIT}%(trailers:only,unfold,separator=%x1d){_UNIT}"


@dataclass(frozen=True)
class FileChange:
    path: str
    added: int
    deleted: int


@dataclass(frozen=True)
class Commit:
    sha: str
    parents: tuple[str, ...]
    committed: datetime  # committer date, in UTC
    subject: str
    trailers: tuple[tuple[str, str], ...]
    files: tuple[FileChange, ...]

    @property
    def merge(self) -> bool:
        return len(self.parents) > 1

    def trailer(self, key: str) -> list[str]:
        """Values of a trailer, its key matched case-insensitively (``Co-authored-by`` = ``Co-Authored-By``)."""
        return [v for k, v in self.trailers if k.lower() == key.lower()]


def git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` (no shell, no pager) and return its output."""
    # git from PATH, like a developer's shell; the arguments are fixed lists built here, never a shell string.
    # core.quotePath=false: a path with non-ASCII letters is printed as it is, not as a quoted octal string (control
    # characters, quotes and backslashes are still escaped, so a path never spans two lines)
    out = subprocess.run(  # noqa: S603
        ["git", "--no-pager", "-c", "core.quotePath=false", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return out.stdout


def has_commits(repo: Path) -> bool:
    try:
        git(repo, "rev-parse", "--verify", "-q", "HEAD")
    except subprocess.CalledProcessError:
        return False
    return True


def is_shallow(repo: Path) -> bool:
    """A shallow clone (CI's default checkout) holds only part of the history."""
    return has_commits(repo) and git(repo, "rev-parse", "--is-shallow-repository").strip() == "true"


def _trailers(raw: str) -> tuple[tuple[str, str], ...]:
    pairs = []
    for item in raw.split(_TRAILER):
        key, sep, value = item.partition(":")
        if sep and key.strip():
            pairs.append((key.strip(), value.strip()))
    return tuple(pairs)


def _files(numstat: str) -> tuple[FileChange, ...]:
    out = []
    for line in numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        # a binary file shows "-": no lines to count
        out.append(
            FileChange(path, int(added) if added.isdigit() else 0, int(deleted) if deleted.isdigit() else 0)
        )
    return tuple(out)


def window(since: date | None, until: date) -> tuple[datetime | None, datetime]:
    """The half-open UTC interval ``[since 00:00Z, until + 1 day 00:00Z)``; no start without ``since``."""
    start = datetime.combine(since, time(), UTC) if since else None
    return start, datetime.combine(until + timedelta(days=1), time(), UTC)


def read_commits(repo: Path, since: date | None = None, until: date | None = None) -> list[Commit]:
    """Every commit reachable from HEAD whose committer date, in UTC, falls in the window of ``since`` and
    ``until`` (whole UTC days, both included), oldest first. An empty repository has none.

    Git is given Unix seconds, so neither the commits' own offsets nor the machine's time zone shift a day; the
    exact window is applied again here."""
    if not has_commits(repo):
        return []
    start, end = window(since, until or date.max - timedelta(days=1))
    args = ["log", "--no-color", "--no-renames", "--numstat", f"--format={_FORMAT}"]
    if start:
        args.append(f"--since=@{int(start.timestamp())}")
    if until:
        args.append(f"--until=@{int(end.timestamp())}")
    commits = []
    for record in git(repo, *args).split(_RECORD):
        if not record.strip():
            continue
        sha, parents, committed, subject, trailers, numstat = record.split(_UNIT, 5)
        when = datetime.fromisoformat(committed).astimezone(UTC)
        if (start and when < start) or when >= end:
            continue
        commits.append(
            Commit(
                sha=sha,
                parents=tuple(parents.split()),
                committed=when,
                subject=subject,
                trailers=_trailers(trailers),
                files=_files(numstat),
            )
        )
    return sorted(commits, key=lambda c: (c.committed, c.sha))
