"""``agentkit.sdlc.spec_progress`` (specs/016 AC1, AC3): per ``specs/NNN-*/`` folder, its status, tasks, commits and
lead time from the first commit to the one that ticked the last task, and the review findings recorded in
``Review-Accepted`` / ``Review-Rejected`` trailers ("not recorded" when a review fix carries none)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from agentkit.sdlc import read_commits, spec_progress
from agentkit.sdlc.specs import _versions
from tests.sdlc_repo import AGENT, Repo

OPEN = "# tasks\n\n- [x] **T1** — a\n- [ ] **T2** — b\n  - [ ] not a task line\n"
DONE = "# tasks\n\n- [x] **T1** — a\n- [x] **T2** — b\n  - [ ] not a task line\n"


def requirements(status: str) -> str:
    return (
        f"# 001 — a: requirements\n\n**Status:** {status}  ·  **Spec section:** x\n\n"
        "- **AC1**: the lead time ends at the commit that set `**Status:** implemented`.\n"
    )


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    r = Repo(tmp_path)
    r.commit(
        "docs: template",
        "2026-11-30T08:00:00+00:00",
        {
            "specs/000-template/tasks.md": "- [ ] **T1** — <task>\n",
            "specs/000-template/requirements.md": "x\n",
        },
    )
    return r


def test_a_done_spec_has_a_lead_time_to_the_commit_that_ticked_the_last_task(repo: Repo) -> None:
    repo.commit(
        "docs: spec 001 — a",
        "2026-12-01T10:00:00+00:00",
        {"specs/001-a/requirements.md": requirements("accepted"), "specs/001-a/tasks.md": OPEN},
    )
    repo.commit("feat: a — spec 001 T1", "2026-12-02T10:00:00+00:00", {"app/a.py": "1\n"})
    # done once, then reopened by a new task: the last run of "all ticked" counts
    repo.commit("feat: b — spec 001 T2", "2026-12-02T16:00:00+00:00", {"specs/001-a/tasks.md": DONE})
    repo.commit(
        "docs: one more task — spec 001",
        "2026-12-03T09:00:00+00:00",
        {"specs/001-a/tasks.md": DONE + "- [ ] **T3** — c\n"},
    )
    repo.commit(
        "feat: c — spec 001 T3",
        "2026-12-03T22:00:00+00:00",
        {"specs/001-a/tasks.md": DONE + "- [x] **T3** — c\n"},
    )
    repo.commit(
        "docs: wrap-up — spec 001",
        "2026-12-04T10:00:00+00:00",
        {
            "specs/001-a/requirements.md": requirements("implemented"),
            "specs/001-a/tasks.md": DONE + "- [x] **T3** — c (reworded)\n",
        },
    )
    repo.commit("feat: later work — spec 0011 T1", "2026-12-05T10:00:00+00:00")
    (spec,) = spec_progress(repo.root, read_commits(repo.root))  # the template is not a spec
    assert (spec.number, spec.slug, spec.status) == ("001", "001-a", "implemented")
    assert (spec.tasks_done, spec.tasks_total) == (3, 3) and spec.done
    assert spec.commits == 6
    assert spec.started is not None and spec.started.isoformat() == "2026-12-01T10:00:00+00:00"
    assert spec.done_at is not None and spec.done_at.isoformat() == "2026-12-03T22:00:00+00:00"
    assert spec.lead_time_hours == 60.0 and not spec.in_progress and not spec.status_not_set


def test_a_spec_in_progress_has_none(repo: Repo) -> None:
    repo.commit(
        "docs: spec 001 — a",
        "2026-12-01T10:00:00+00:00",
        {"specs/001-a/requirements.md": requirements("accepted"), "specs/001-a/tasks.md": OPEN},
    )
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.in_progress and spec.done_at is None and spec.lead_time_hours is None
    assert (spec.tasks_done, spec.tasks_total) == (1, 2)


def test_done_without_the_status_is_flagged(repo: Repo) -> None:
    repo.commit(
        "feat: all at once — spec 001",
        "2026-12-01T10:00:00+00:00",
        {"specs/001-a/requirements.md": requirements("accepted"), "specs/001-a/tasks.md": DONE},
    )
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.done and spec.status_not_set and spec.status == "accepted"
    assert spec.lead_time_hours == 0.0  # written and finished in one commit


def test_a_status_quoted_in_prose_is_not_the_status(repo: Repo) -> None:
    text = "# 001\n\nA spec is done when `**Status:** implemented` is set.\n\n**Status:** draft  ·  x\n"
    repo.commit("docs: spec 001", "2026-12-01T10:00:00+00:00", {"specs/001-a/requirements.md": text})
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.status == "draft"
    assert spec.tasks_total == 0 and not spec.done and spec.lead_time_hours is None  # no tasks: never done


def test_bold_labelled_tasks_count(repo: Repo) -> None:
    tasks = (
        "# tasks\n\n- [x] **T1** — a\n- [ ] **T1b** — a follow-up\n- [x] **Review** — the fixes\n"
        "  - [ ] a sub-item, not a task\n- [ ] plain text, not a task\n\n## Verification\n"
    )
    repo.commit("docs: spec 001", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": tasks})
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert (spec.tasks_done, spec.tasks_total) == (
        2,
        3,
    ) and not spec.done  # the open T1b keeps it in progress


def test_specs_are_read_from_head(repo: Repo) -> None:
    repo.commit(
        "docs: spec 001",
        "2026-12-01T10:00:00+00:00",
        {"specs/001-a/requirements.md": requirements("accepted"), "specs/001-a/tasks.md": OPEN},
    )
    repo.write("specs/001-a/tasks.md", DONE)  # ticked, not committed
    repo.write("specs/001-a/requirements.md", requirements("implemented"))
    repo.write("specs/002-b/tasks.md", DONE)  # a folder that is not committed at all
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert (spec.slug, spec.status, spec.tasks_done, spec.done) == ("001-a", "accepted", 1, False)


def test_a_renamed_folder_keeps_its_history(repo: Repo) -> None:
    repo.commit("docs: spec 001", "2026-12-01T10:00:00+00:00", {"specs/001-old-name/tasks.md": OPEN})
    repo.commit(
        "feat: the rest — spec 001 T2", "2026-12-02T10:00:00+00:00", {"specs/001-old-name/tasks.md": DONE}
    )
    repo.git("mv", "specs/001-old-name", "specs/001-new-name")
    repo.commit("docs: rename spec 001", "2026-12-03T10:00:00+00:00")
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.slug == "001-new-name"
    assert spec.started is not None and spec.started.isoformat() == "2026-12-01T10:00:00+00:00"
    assert (
        spec.done_at is not None and spec.done_at.isoformat() == "2026-12-02T10:00:00+00:00"
    )  # not the rename
    assert spec.lead_time_hours == 24.0


def test_counts_are_windowed_but_lead_time_uses_the_whole_history(repo: Repo) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    repo.commit("fix: spec 001 review\n\nReview-Accepted: 4\nReview-Rejected: 1", "2026-12-02T10:00:00+00:00")
    repo.commit("feat: b — spec 001 T2", "2026-12-08T10:00:00+00:00", {"specs/001-a/tasks.md": DONE})
    repo.commit(
        "fix: spec 001 second review\n\nReview-Accepted: 1\nReview-Rejected: 0", "2026-12-08T11:00:00+00:00"
    )
    (spec,) = spec_progress(repo.root, read_commits(repo.root, since=date(2026, 12, 7)))
    assert (spec.commits, spec.review_fixes, spec.review_accepted, spec.review_rejected) == (2, 1, 1, 0)
    assert spec.started is not None and spec.started.isoformat() == "2026-12-01T10:00:00+00:00"
    assert spec.lead_time_hours == 168.0  # from the first commit, before the window


def test_review_trailers_are_summed_per_spec(repo: Repo) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    repo.commit("docs: spec 002 — b", "2026-12-01T11:00:00+00:00", {"specs/002-b/tasks.md": OPEN})
    # the convention: the review trailers share the last paragraph with Co-Authored-By, where git reads trailers
    repo.commit(
        f"fix: spec 001 review findings — T3\n\nWhy.\n\nReview-Accepted: 5\nReview-Rejected: 2\n{AGENT}",
        "2026-12-02T10:00:00+00:00",
    )
    repo.commit(
        f"fix: second look — spec 001 review\n\n{AGENT}\nReview-Accepted: 1\nReview-Rejected: 0",
        "2026-12-03T10:00:00+00:00",
    )
    repo.commit("feat: no review here — spec 002 T1", "2026-12-03T11:00:00+00:00")
    one, two = spec_progress(repo.root, read_commits(repo.root))
    assert (one.review_fixes, one.review_recorded, one.review_accepted, one.review_rejected) == (2, 2, 6, 2)
    assert (two.review_fixes, two.review_recorded, two.review_accepted) == (0, 0, None)  # no review fix


def test_a_review_fix_without_trailers_is_not_recorded(repo: Repo) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    repo.commit("fix: spec 001 review findings\n\nReview-Accepted: 4", "2026-12-02T10:00:00+00:00")
    repo.commit("fix: more — spec 001 review", "2026-12-03T10:00:00+00:00")  # an older habit: no trailers
    # trailers in a paragraph of their own above another one are body text to git, not trailers
    repo.commit(
        f"fix: spec 001 review again\n\nReview-Accepted: 3\nReview-Rejected: 1\n\nA closing note.\n\n{AGENT}",
        "2026-12-04T10:00:00+00:00",
    )
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert (spec.review_fixes, spec.review_recorded) == (3, 0)
    assert spec.review_accepted is None and spec.review_rejected is None  # never a misleading zero


def test_partly_recorded_reviews_say_how_many(repo: Repo) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    repo.commit("fix: spec 001 review findings", "2026-12-02T10:00:00+00:00")
    repo.commit(
        "fix: spec 001 second review\n\nReview-Accepted: 7\nReview-Rejected: 0", "2026-12-03T10:00:00+00:00"
    )
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert (spec.review_fixes, spec.review_recorded, spec.review_accepted, spec.review_rejected) == (
        2,
        1,
        7,
        0,
    )


@pytest.mark.parametrize(
    ("subject", "counted"),
    [
        ("fix: spec 001 review findings", True),
        ("Fix: Review of spec 001", True),
        ("feat: spec 001 review findings", False),  # not a fix
        ("fix: spec 001 typo", False),  # no review
        ("fix: review findings — spec 0011", False),  # another spec
        ("fix: review findings", False),  # no spec
        ("fix(web)!: spec 001 review", True),
        ("fixup! fix: spec 001 review", False),  # an autosquash commit, not a fix
        ("fixture: spec 001 review data", False),
        ("fix: spec 001 reviewer config", False),  # the word review, not a longer one
    ],
)
def test_review_fix_needs_fix_review_and_the_spec_number(repo: Repo, subject: str, counted: bool) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    repo.commit(f"{subject}\n\nReview-Accepted: 1\nReview-Rejected: 0", "2026-12-02T10:00:00+00:00")
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.review_fixes == int(counted)


def test_a_merge_that_brings_the_last_tick_is_the_done_commit(repo: Repo) -> None:
    """A merge prints no files under ``--name-only`` unless it is diffed against a parent: without that, the version
    it leaves would read as "not ticked" and a done spec would lose its lead time."""
    tasks = "# tasks\n\n- [x] **T1** — a\n- [ ] **T2** — b\n\nnotes\n"
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": tasks})
    repo.git("checkout", "-q", "-b", "side")
    repo.commit(
        "feat: b — spec 001 T2",
        "2026-12-02T10:00:00+00:00",
        {"specs/001-a/tasks.md": tasks.replace("- [ ] **T2**", "- [x] **T2**")},
    )
    repo.git("checkout", "-q", "main")
    repo.commit(
        "docs: notes — spec 001",
        "2026-12-03T10:00:00+00:00",
        {"specs/001-a/tasks.md": tasks + "more notes\n"},
    )
    repo.git("merge", "-q", "--no-ff", "--no-edit", "side", when="2026-12-04T10:00:00+00:00")
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.done
    assert (
        spec.done_sha == repo.git("rev-parse", "HEAD").strip()
    )  # the merge: main had an open task until then
    assert spec.lead_time_hours == 72.0


def test_the_first_commit_is_the_oldest_by_date_not_by_log_order(repo: Repo) -> None:
    # a commit made later with an older committer date (a rebase, a skewed clock) is still the oldest
    repo.commit("docs: spec 001 — a", "2026-12-05T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    first = repo.commit("docs: spec 001 notes", "2026-12-01T10:00:00+00:00", {"specs/001-a/notes.md": "x\n"})
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert spec.started_sha == first
    assert spec.started is not None and spec.started.day == 1


def test_a_trailer_count_must_be_ascii_digits(repo: Repo) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    repo.commit("fix: spec 001 review\n\nReview-Accepted: ²\nReview-Rejected: 0", "2026-12-02T10:00:00+00:00")
    (spec,) = spec_progress(repo.root, read_commits(repo.root))
    assert (spec.review_fixes, spec.review_recorded) == (1, 0)  # not a crash, not a count


def test_a_missing_object_whose_name_has_spaces_is_missing(repo: Repo) -> None:
    repo.commit("docs: spec 001 — a", "2026-12-01T10:00:00+00:00", {"specs/001-a/tasks.md": OPEN})
    # git echoes a missing object's name before "missing": a name holding " blob 5" must not read as a header
    assert _versions(repo.root, ["HEAD:specs/016-x blob 5/tasks.md", "HEAD:specs/001-a/tasks.md"]) == [
        None,
        OPEN.encode(),
    ]
