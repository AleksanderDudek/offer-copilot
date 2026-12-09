"""Progress of each feature spec (``specs/NNN-<slug>/``): status, tasks, commits, lead time and review findings.

Conventions it reads (``docs/agentic-sdlc.md``, specs/016 "Definitions"):
- a commit subject names its spec as ``spec NNN`` (``feat: … — spec 016 T1``);
- ``requirements.md`` has a line starting ``**Status:** draft | accepted | implemented``;
- ``tasks.md`` lists tasks as top-level checkboxes with a bold label (``- [x] **T1** — …``, ``**T1b**``,
  ``**Review**``); the spec is done when every one is ticked, and its done commit is the one that ticked the last;
- a review fix is a commit naming the spec whose subject is ``fix:`` (``fix(scope)!:`` too) and mentions review,
  with ``Review-Accepted: <n>`` and ``Review-Rejected: <n>`` trailers in its last paragraph.

Everything is read from git — the folders and files from ``HEAD``, never the working tree — so the same commit gives
the same answer.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agentkit.sdlc.git import Commit, git

_FOLDER = re.compile(r"^(?P<number>\d{3})-[a-z0-9-]+$")
# a top-level checkbox with a bold label; indented checkboxes are sub-items
_TASK = re.compile(r"^- \[(?P<done>[ xX])\] \*\*[^*\n]+\*\*")
_FIX = re.compile(r"^fix(\([^)]*\))?!?:", re.IGNORECASE)
_REVIEW = re.compile(r"\breview\b", re.IGNORECASE)
# the header line, not a criterion that quotes the marker in prose
_STATUS = re.compile(r"^\*\*Status:\*\*\s*(?P<status>[a-z]+)\b", re.MULTILINE)


@dataclass(frozen=True)
class SpecProgress:
    number: str
    slug: str
    status: str | None
    tasks_done: int
    tasks_total: int
    commits: int  # in the report's window
    started: datetime | None  # the oldest commit touching the folder
    done_at: datetime | None  # the commit that ticked the last task
    review_fixes: int  # in the report's window
    review_recorded: int  # review fixes carrying both trailers
    review_accepted: int | None  # summed over the recorded fixes; None when none recorded them
    review_rejected: int | None
    started_sha: str | None = None
    done_sha: str | None = None

    @property
    def done(self) -> bool:
        return self.tasks_total > 0 and self.tasks_done == self.tasks_total

    @property
    def in_progress(self) -> bool:
        return not self.done

    @property
    def status_not_set(self) -> bool:
        """Every task ticked, but ``requirements.md`` does not say ``implemented``."""
        return self.done and self.status != "implemented"

    @property
    def same_commit(self) -> bool:
        """Written and finished in one commit: compared by commit, since two commits can share a second."""
        return self.done_sha is not None and self.done_sha == self.started_sha

    @property
    def lead_time_hours(self) -> float | None:
        """From the first commit touching the folder to the commit that ticked the last task."""
        if not self.done or self.started is None or self.done_at is None:
            return None
        return round((self.done_at - self.started).total_seconds() / 3600, 1)


def names_spec(commit: Commit, number: str) -> bool:
    return re.search(rf"\bspec {re.escape(number)}\b", commit.subject, re.IGNORECASE) is not None


def is_review_fix(commit: Commit, number: str) -> bool:
    return (
        names_spec(commit, number)
        and bool(_FIX.match(commit.subject))
        and bool(_REVIEW.search(commit.subject))
    )


_DIGITS = re.compile(r"[0-9]+")


def _count(commit: Commit, key: str) -> int | None:
    values = commit.trailer(key)
    return int(values[-1]) if values and _DIGITS.fullmatch(values[-1]) else None


def _tally(text: str) -> tuple[int, int]:
    marks = [m.group("done") for line in text.splitlines() if (m := _TASK.match(line))]
    return sum(1 for d in marks if d in "xX"), len(marks)


def _status(text: str | None) -> str | None:
    m = _STATUS.search(text) if text else None
    return m.group("status") if m else None


def _text(blob: bytes | None) -> str | None:
    return blob.decode("utf-8", "replace") if blob is not None else None


def _glob(specs_dir: str, number: str, path: str) -> str:
    """A pathspec for ``<specs_dir>/<number>-*/<path>`` under any slug, so a renamed folder keeps its history."""
    return f":(glob){specs_dir}/{number}-*/{path}"


def _first_touch(repo: Path, specs_dir: str, number: str) -> tuple[str, datetime] | None:
    """The oldest commit touching the folder, by commit date: log order is not date order when dates are skewed."""
    touches = [
        (datetime.fromisoformat(when).astimezone(UTC), sha)
        for line in git(repo, "log", "--format=%H %cI", "--", _glob(specs_dir, number, "**")).splitlines()
        if line.strip()
        for sha, when in [line.split(" ", 1)]
    ]
    if not touches:
        return None
    when, sha = min(touches)
    return sha, when


def _versions(repo: Path, objects: list[str]) -> list[bytes | None]:
    """The contents of ``<sha>:<path>`` objects in one ``git cat-file --batch``; ``None`` for a missing one."""
    out = subprocess.run(  # noqa: S603 - fixed arguments, the object names come from git itself
        ["git", "--no-pager", "-C", str(repo), "cat-file", "--batch"],  # noqa: S607
        input=("\n".join(objects) + "\n").encode(),
        check=True,
        capture_output=True,
    ).stdout
    blobs: list[bytes | None] = []
    pos = 0
    for _ in objects:
        end = out.index(b"\n", pos)
        header = out[pos:end].split()
        pos = end + 1
        # "<name> missing" (the file was deleted in that commit): checked from the end, since the name may hold spaces
        if header[-1:] == [b"missing"] or len(header) != 3 or header[1] != b"blob":
            blobs.append(None)
            continue
        size = int(header[2])
        blobs.append(out[pos : pos + size])
        pos += size + 1  # the content is followed by a newline
    return blobs


def _done_at(repo: Path, specs_dir: str, number: str) -> tuple[str, datetime] | None:
    """The first commit of the last unbroken run of versions of the spec's ``tasks.md`` with every task ticked. A
    merge is compared with its first parent, so a merge that brings the last tick in is a version like any other."""
    log = []  # (commit time, the paths of tasks.md the commit touched: two when it renamed the folder)
    raw = git(
        repo,
        "log",
        "--reverse",
        "--diff-merges=first-parent",
        "--format=%x1e%H %cI",
        "--name-only",
        "--",
        _glob(specs_dir, number, "tasks.md"),
    )
    for record in raw.split("\x1e"):
        lines = [line for line in record.splitlines() if line.strip()]
        if lines:
            sha, when = lines[0].split(" ", 1)
            log.append((sha, when, [f"{sha}:{path}" for path in lines[1:]]))
    if not log:
        return None
    blobs = iter(_versions(repo, [obj for _, _, objs in log for obj in objs]))
    done_at: tuple[str, datetime] | None = None
    for sha, when, objs in log:
        # the version the commit left: a deleted path (the old name of a renamed folder) is missing
        found = [b for b in (next(blobs) for _ in objs) if b is not None]
        done, total = _tally(found[0].decode("utf-8", "replace")) if found else (0, 0)
        ticked = total > 0 and done == total
        # a version with an open task ends the run; the next fully ticked one starts a new run
        done_at = (done_at or (sha, datetime.fromisoformat(when).astimezone(UTC))) if ticked else None
    return done_at


def _folders(repo: Path, specs_dir: str) -> list[str]:
    """``NNN-slug`` folders of ``specs_dir`` at ``HEAD``, in order."""
    try:
        listed = git(repo, "ls-tree", "-d", "--name-only", "HEAD", f"{specs_dir}/").splitlines()
    except subprocess.CalledProcessError:  # no commit yet
        return []
    return sorted(name for path in listed if _FOLDER.match(name := path.rpartition("/")[2]))


def spec_progress(repo: Path, commits: list[Commit], specs_dir: str = "specs") -> list[SpecProgress]:
    """Every ``specs/NNN-*`` folder at ``HEAD`` but the template (``000``), in number order. Status and tasks are
    read from ``HEAD``; the first commit and the done commit from the whole history; commits and review findings
    from ``commits`` (the report's window)."""
    folders = [f for f in _folders(repo, specs_dir) if not f.startswith("000")]
    files = _versions(
        repo, [f"HEAD:{specs_dir}/{f}/{name}" for f in folders for name in ("requirements.md", "tasks.md")]
    )
    out = []
    for i, folder in enumerate(folders):
        number = folder[:3]
        requirements, tasks = _text(files[2 * i]), _text(files[2 * i + 1])
        mine = [c for c in commits if names_spec(c, number)]
        fixes = [c for c in mine if is_review_fix(c, number)]
        counts = [(_count(c, "Review-Accepted"), _count(c, "Review-Rejected")) for c in fixes]
        recorded = [(a, r) for a, r in counts if a is not None and r is not None]
        done, total = _tally(tasks) if tasks else (0, 0)
        first = _first_touch(repo, specs_dir, number)
        last = _done_at(repo, specs_dir, number) if total and done == total else None
        out.append(
            SpecProgress(
                number=number,
                slug=folder,
                status=_status(requirements),
                tasks_done=done,
                tasks_total=total,
                commits=len(mine),
                started=first[1] if first else None,
                done_at=last[1] if last else None,
                review_fixes=len(fixes),
                review_recorded=len(recorded),
                review_accepted=sum(a for a, _ in recorded) if recorded else None,
                review_rejected=sum(r for _, r in recorded) if recorded else None,
                started_sha=first[0] if first else None,
                done_sha=last[0] if last else None,
            )
        )
    return out
