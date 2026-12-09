"""The SDLC metrics report and its command (specs/016 AC3–AC7): the eval trend follows the gate's own rule, every
source is named with the reason it was or was not used, the same inputs give the same bytes, and the optional
sources (GitHub, Postgres) are touched only when asked for — without ever printing the token."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from agentkit.sdlc.github import GRAPHQL_URL
from agentkit.sdlc.report import findings, lead_time
from agentkit.sdlc.specs import SpecProgress
from evals import gate
from scripts import sdlc_metrics
from scripts.sdlc_metrics import eval_trend, main
from tests.sdlc_repo import AGENT, Repo

TOKEN = "ghp_do-not-print-this"
PINNED = ["--generated-at", "2026-12-09T12:00:00Z", "--until", "2026-12-09"]
CHUNKING = {
    "kind": "chunking",
    "where": {"meta.embeddings": "hash:256"},
    "checks": [{"metric": "aggregate.mrr", "min": 0.8}, {"metric": "aggregate.misses", "max": 2}],
}


def result(stamp: str, mrr: float | None, misses: int = 1, **meta: Any) -> dict[str, Any]:
    aggregate: dict[str, Any] = {"misses": misses}
    if mrr is not None:
        aggregate["mrr"] = mrr
    return {
        "kind": "chunking",
        "created_at": stamp,
        "meta": {"embeddings": "hash:256", **meta},
        "aggregate": aggregate,
    }


def write(folder: Path, name: str, data: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    r = Repo(tmp_path / "repo")
    r.commit(
        f"docs: spec 001 — a\n\n{AGENT}",
        "2026-12-01T10:00:00+00:00",
        {
            "specs/001-a/requirements.md": "# 001\n\n**Status:** accepted  ·  x\n",
            "specs/001-a/tasks.md": "- [x] **T1** — a\n- [ ] **T2** — b\n",
            "app/a.py": "x = 1\n",
        },
    )
    r.commit(
        f"fix: spec 001 review\n\n{AGENT}\nReview-Accepted: 2\nReview-Rejected: 1",
        "2026-12-02T10:00:00+00:00",
    )
    monkeypatch.setenv("EVAL_RESULTS_DIR", str(tmp_path / "results"))  # empty: no results directory
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    return r


def run(repo: Repo, capsys: pytest.CaptureFixture[str], *args: str) -> str:
    assert main(["--repo", str(repo.root), *PINNED, *args]) == 0
    return capsys.readouterr().out


# ---- eval trend --------------------------------------------------------------------------------------------------


def test_eval_trend_follows_the_gate_rules(tmp_path: Path) -> None:
    results, baselines = tmp_path / "results", tmp_path / "baseline"
    write(baselines, "chunking", CHUNKING)
    write(results, "a", result("20261201T100000Z", 0.82, misses=2))
    write(results, "b", result("20261203T100000Z", 0.90, misses=0))
    write(results, "c", result("20261205T100000Z", 0.85, misses=1))
    write(results, "other-config", result("20261206T100000Z", 0.10, embeddings="fastembed"))
    write(results, "private", result("20261207T100000Z", 0.10, private=True))
    write(results, "after", result("20261210T000000Z", 0.10))  # created after the window ends
    write(results, "other-kind", {**result("20261206T100000Z", 0.10), "kind": "golden"})

    mrr, misses = eval_trend(results, baselines, datetime(2026, 12, 9, tzinfo=UTC).date())
    assert (mrr.baseline, mrr.metric, mrr.bound, mrr.n, mrr.missing) == (
        "chunking",
        "aggregate.mrr",
        "≥ 0.8",
        3,
        0,
    )
    assert (mrr.first, mrr.latest, mrr.best, mrr.worst) == (
        0.82,
        0.85,
        0.90,
        0.82,
    )  # min check: highest is best
    assert (misses.bound, misses.best, misses.worst) == ("≤ 2", 0.0, 2.0)  # max check: lowest is best
    # the newest result is the one the gate would pick, judged by the gate's own check
    picked = gate.newest(
        sorted(
            (json.loads(p.read_text()) for p in results.glob("*.json") if p.stem != "after"),
            key=lambda r: r["created_at"],
            reverse=True,
        ),
        CHUNKING,
    )
    assert picked is not None and picked["created_at"] == "20261205T100000Z"
    assert (
        [row["ok"] for row in gate.check(CHUNKING, picked)]
        == [mrr.latest_ok, misses.latest_ok]
        == [True, True]
    )


def test_a_metric_with_a_min_and_a_max_check_gets_each_verdict(tmp_path: Path) -> None:
    results, baselines = tmp_path / "results", tmp_path / "baseline"
    both = {
        **CHUNKING,
        "checks": [{"metric": "aggregate.mrr", "min": 0.8}, {"metric": "aggregate.mrr", "max": 0.84}],
    }
    write(baselines, "chunking", both)
    write(results, "a", result("20261205T100000Z", 0.85))
    low, high = eval_trend(results, baselines, datetime(2026, 12, 9, tzinfo=UTC).date())
    assert (low.bound, low.latest_ok) == ("≥ 0.8", True)
    assert (high.bound, high.latest_ok) == ("≤ 0.84", False)  # not the other check's verdict


def test_the_report_says_when_a_status_was_forgotten_and_totals_the_findings(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.commit(
        "feat: b — spec 001 T2",
        "2026-12-03T10:00:00+00:00",
        {"specs/001-a/tasks.md": "- [x] **T1** — a\n- [x] **T2** — b\n"},
    )
    out = run(repo, capsys)
    assert "| tasks done, status not set |" in out
    assert (
        "- **Review findings:** 2 accepted and 1 rejected in 1 spec that recorded them; 0 specs with review fixes "
        "did not record them." in out
    )


def test_eval_trend_counts_missing_values_and_keeps_baselines_apart(tmp_path: Path) -> None:
    results, baselines = tmp_path / "results", tmp_path / "baseline"
    write(baselines, "full", {**CHUNKING, "where": {"meta.embeddings": "hash:256", "meta.only": None}})
    write(baselines, "smoke", {**CHUNKING, "where": {"meta.embeddings": "hash:256", "meta.only": ["x"]}})
    write(baselines, "unused", {**CHUNKING, "kind": "injection"})
    write(results, "a", result("20261201T100000Z", 0.9, only=None))
    write(results, "b", result("20261202T100000Z", None, only=None))  # the newest gives no number
    write(results, "c", result("20261202T100000Z", 0.95, only=["x"]))

    rows = {(t.baseline, t.metric): t for t in eval_trend(results, baselines, datetime(2026, 12, 9).date())}
    full, smoke, unused = (
        rows["full", "aggregate.mrr"],
        rows["smoke", "aggregate.mrr"],
        rows["unused", "aggregate.mrr"],
    )
    assert (full.n, full.missing, full.first, full.best) == (1, 1, 0.9, 0.9)
    assert (full.latest, full.latest_ok) == (None, False)  # the newest has no value: "missing", and it fails
    assert (smoke.n, smoke.missing, smoke.latest, smoke.latest_ok) == (1, 0, 0.95, True)
    assert (unused.n, unused.missing, unused.first, unused.latest_ok) == (0, 0, None, None)  # "no result"


# ---- rendering ---------------------------------------------------------------------------------------------------


def spec(fixes: int, recorded: int, accepted: int | None, rejected: int | None) -> SpecProgress:
    return SpecProgress("001", "001-a", "accepted", 0, 1, 1, None, None, fixes, recorded, accepted, rejected)


def test_findings_render_no_review_not_recorded_and_partial() -> None:
    assert findings(spec(0, 0, None, None)) == "no review fix"
    assert findings(spec(2, 0, None, None)) == "not recorded"
    assert findings(spec(2, 2, 3, 0)) == "3 / 0"
    assert findings(spec(3, 1, 7, 0)) == "7 / 0 (1 of 3 fixes recorded)"


def test_lead_time_renders_same_commit_minutes_hours_and_days() -> None:
    start = datetime(2026, 12, 1, 10, tzinfo=UTC)

    def done_after(delta: timedelta | None, total: int = 1, same: bool = False) -> SpecProgress:
        end = None if delta is None else start + delta
        return SpecProgress(
            "001",
            "001-a",
            "implemented",
            total,
            total,
            1,
            start,
            end,
            0,
            0,
            None,
            None,
            "a",
            "a" if same else "b",
        )

    assert lead_time(done_after(timedelta(0), same=True)) == "same commit"
    assert lead_time(done_after(timedelta(0))) == "0 min"  # two commits in one second are still two commits
    assert lead_time(done_after(timedelta(minutes=1))) == "1 min"  # not "same commit": 0.0 h after rounding
    assert lead_time(done_after(timedelta(hours=2, minutes=36))) == "2.6 h"
    assert lead_time(done_after(timedelta(days=3))) == "3.0 d"
    assert lead_time(done_after(None)) == "—"
    assert lead_time(done_after(timedelta(hours=1), total=0)) == "—"  # no tasks: never done


def test_unavailable_sources_are_named_with_their_reason(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    out = run(repo, capsys)
    assert "| GitHub pull requests | no | not asked for (--github) |" in out
    assert "| Postgres runs | no | not asked for (--from-db) |" in out
    assert "| eval results | no | no results directory (EVAL_RESULTS_DIR) |" in out
    assert "_Not available: not asked for (--github)._" in out
    assert "_Not available: not asked for (--from-db)._" in out
    assert "| `001-a` | in progress (accepted) | 1/2 | 2 | — | 1 | 2 / 1 |" in out


def test_the_same_inputs_give_the_same_report(
    repo: Repo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = run(repo, capsys)
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()  # Python's own clock follows TZ only after tzset; git, a subprocess, reads it anyway
    try:
        assert run(repo, capsys) == first
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    # --generated-at alone pins the window too: its UTC date is the default --until
    assert main(["--repo", str(repo.root), "--generated-at", "2026-12-09T12:00:00Z"]) == 0
    assert capsys.readouterr().out == first
    assert run(repo, capsys, "--json") == run(repo, capsys, "--json")


def test_json_prints_the_same_data_and_exits_0(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    data = json.loads(run(repo, capsys, "--json"))
    assert (data["since"], data["until"], data["generated_at"]) == (
        None,
        "2026-12-09",
        "2026-12-09T12:00:00+00:00",
    )
    assert (data["commits"], data["agent_assisted"]) == (2, 2)
    (s,) = data["specs"]
    assert (s["slug"], s["review_accepted"], s["review_rejected"], s["done"], s["lead_time_hours"]) == (
        "001-a",
        2,
        1,
        False,
        None,
    )
    assert data["pulls"] == {"unavailable": "not asked for (--github)"}
    assert data["cost"] == {"unavailable": "not asked for (--from-db)"}
    assert [w["week"] for w in data["weeks"]] == ["2026-W49"]


@pytest.mark.parametrize(
    "args",
    [
        ["--since", "2026-13-01"],
        ["--since", "2026-12-09", "--until", "2026-12-01"],
        ["--generated-at", "soon"],
        ["--github", "acme/app is:public org:someone-else"],
        ["--github", "acme/app|x"],
        ["--ai-pattern", ""],
        ["--ai-login", " "],
        ["--repo", "/"],
    ],
    ids=[
        "bad-date",
        "since-after-until",
        "bad-time",
        "slug-qualifiers",
        "slug-pipe",
        "empty-pattern",
        "blank-login",
        "not-a-repo",
    ],
)
def test_bad_arguments_exit_2(args: list[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(args)
    assert exit_.value.code == 2


def test_write_replaces_the_report(
    repo: Repo, capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "docs" / "reports" / "sdlc-metrics.md"
    target.parent.mkdir(parents=True)
    target.write_text("an old report\nwith a hand edit\n", encoding="utf-8")
    monkeypatch.setattr(sdlc_metrics, "REPORT", target)
    monkeypatch.setattr(sdlc_metrics, "ROOT", tmp_path)
    markdown = run(repo, capsys)
    assert run(repo, capsys, "--write") == ""  # the report goes to the file, not stdout
    assert target.read_text(encoding="utf-8") == markdown


def test_a_shallow_clone_is_marked_partial(
    repo: Repo, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert "Partial" not in run(repo, capsys)
    clone = tmp_path / "shallow"
    Repo.clone(f"file://{repo.root}", clone, "--depth", "1")
    out = run(Repo.at(clone), capsys)
    assert "a shallow clone: the history is incomplete |" in out
    assert out.count("**Partial:** this is a shallow clone") == 3  # the summary, the specs and the weeks
    assert json.loads(run(Repo.at(clone), capsys, "--json"))["partial_history"] is True


# ---- optional sources --------------------------------------------------------------------------------------------


def search(*nodes: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": {
                "search": {
                    "issueCount": len(nodes),
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": list(nodes),
                }
            }
        },
    )


def test_github_is_called_only_with_the_flag(
    repo: Repo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(GRAPHQL_URL).mock(return_value=search())
        run(repo, capsys)
        monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
        run(repo, capsys)  # a token alone does not reach out
        assert not route.called
        out = run(repo, capsys, "--github", "acme/copilot")
    assert route.call_count == 1
    assert json.loads(route.calls[0].request.content)["variables"]["q"].startswith("repo:acme/copilot ")
    assert "| GitHub pull requests | yes | acme/copilot, AI reviewers claude |" in out


@pytest.mark.parametrize(
    ("origin", "slug"),
    [
        ("https://github.com/acme/copilot.git", "acme/copilot"),
        ("git@github.com:acme/copilot.git", "acme/copilot"),
        ("https://gitlab.com/acme/copilot.git", None),
        ("https://notgithub.com/acme/copilot.git", None),  # the host is github.com, not a name containing it
        ("https://gitlab.example.com/mirror/github.com/acme/copilot.git", None),
        ("https://user:secret@github.com/acme/copilot", "acme/copilot"),
        (None, None),
    ],
    ids=["https", "ssh", "gitlab", "not-github", "mirror-path", "credentials", "no-origin"],
)
def test_bare_github_takes_the_slug_from_origin(
    repo: Repo,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    origin: str | None,
    slug: str | None,
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    if origin:
        repo.git("remote", "add", "origin", origin)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(GRAPHQL_URL).mock(return_value=search())
        out = run(repo, capsys, "--github")
    if slug:
        assert route.call_count == 1
        assert json.loads(route.calls[0].request.content)["variables"]["q"].startswith(f"repo:{slug} ")
    else:
        assert not route.called
        assert "_Not available: origin is not a github.com repository: pass --github owner/repo._" in out


def test_without_since_pull_requests_start_at_the_first_commit(
    repo: Repo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    with respx.mock:
        route = respx.post(GRAPHQL_URL).mock(return_value=search())
        run(repo, capsys, "--github", "acme/copilot")
    query = json.loads(route.calls[0].request.content)["variables"]["q"]
    assert (
        "merged:2026-12-01T00:00:00+00:00..2026-12-09T23:59:59+00:00" in query
    )  # the first commit's UTC day


@pytest.mark.parametrize("status", [401, 500])
def test_the_token_is_in_neither_the_report_nor_the_json(
    repo: Repo,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    with respx.mock, caplog.at_level(logging.DEBUG):
        respx.post(GRAPHQL_URL).mock(return_value=httpx.Response(status, text=f"bad credentials {TOKEN}"))
        markdown = run(repo, capsys, "--github", "acme/copilot")
        as_json = run(repo, capsys, "--github", "acme/copilot", "--json")
    assert f"_Not available: GitHub answered HTTP {status}._" in markdown
    assert json.loads(as_json)["pulls"] == {"unavailable": f"GitHub answered HTTP {status}"}
    assert TOKEN not in markdown and TOKEN not in as_json and TOKEN not in caplog.text


def test_from_db_without_database_url_is_unavailable(
    repo: Repo, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*_: Any) -> None:
        raise AssertionError("no database address was given: nothing may be read")

    monkeypatch.setattr(sdlc_metrics, "cost", never)
    out = run(repo, capsys, "--from-db")
    assert "| Postgres runs | no | DATABASE_URL is not set |" in out
    assert "_Not available: DATABASE_URL is not set._" in out
