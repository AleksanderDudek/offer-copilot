"""specs/016 AC6: LLM cost from ``runs`` — per ISO week of the UTC creation time over every run in the window, and
per finished run by model profile and mode, with runs on an unrecorded profile or with overrides kept apart and
without an estimate. A database that cannot be read leaves the rest of the report."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scripts.sdlc_metrics import NO_PROFILE, cost, estimates, main
from tests.sdlc_repo import Repo

RUNS = [
    # id, created_at, profile, mode, status, cost, overrides
    ("sunday", "2026-12-06T23:30:00+00:00", "cheap", "full", "done", 0.10, {}),  # Sunday late UTC: week 49
    ("monday", "2026-12-07T01:30:00+02:00", "cheap", "full", "done", 0.30, {}),  # also Sunday in UTC: week 49
    ("unnamed", "2026-12-07T11:00:00+00:00", None, "full", "rejected", 0.20, {}),
    ("override", "2026-12-07T12:00:00+00:00", "cheap", "full", "done", 0.50, {"writing": "claude-opus-5-5"}),
    ("quick", "2026-12-08T09:00:00+00:00", "cheap", "quick", "awaiting_triage", 0.01, {}),
    (
        "retired",
        "2026-12-08T09:30:00+00:00",
        "gone-profile",
        "full",
        "done",
        0.07,
        {},
    ),  # no longer configured
    ("failed", "2026-12-08T10:00:00+00:00", "cheap", "full", "error", 0.05, {}),  # spent, not finished
    ("running", "2026-12-08T11:00:00+00:00", "cheap", "full", "running", 0.02, {}),
    ("before", "2026-11-30T23:59:59+00:00", "cheap", "full", "done", 9.00, {}),  # outside the window
    ("after", "2026-12-10T00:00:00+00:00", "cheap", "full", "done", 9.00, {}),
]


async def test_cost_per_week_and_per_profile(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with clean_db.connection() as conn:
        for run_id, created, profile, mode, status, usd, overrides in RUNS:
            await conn.execute(
                """INSERT INTO runs (id, input, status, mode, model_profile, model_overrides, cost_usd, created_at)
                   VALUES (%s, 'offer', %s, %s, %s, %s, %s, %s)""",
                (run_id, status, mode, profile, Jsonb(overrides), usd, created),
            )

    # a session in Tokyo, where Monday 01:30+02:00 is Monday morning: the weeks must still be UTC weeks
    monkeypatch.setenv("PGTZ", "Asia/Tokyo")
    section, source = await cost(migrated_url, date(2026, 12, 1), date(2026, 12, 9), tmp_path)

    weeks = {w.week: (w.runs, w.total_usd) for w in section.weeks}
    assert weeks == {"2026-W49": (2, 0.4), "2026-W50": (6, 0.85)}  # every status, nothing outside the window
    rows = {(p.profile, p.mode, p.overridden): p for p in section.profiles}
    assert set(rows) == {
        ("cheap", "full", False),
        ("cheap", "full", True),
        ("cheap", "quick", False),
        ("gone-profile", "full", False),
        (NO_PROFILE, "full", False),
    }
    expected, priced = estimates(tmp_path)  # no golden result in tmp_path: the priors for both modes
    assert source == priced and "priors" in source
    full = rows["cheap", "full", False]
    assert (full.runs, full.p50_usd, full.p95_usd) == (2, 0.2, 0.29)  # interpolated, as percentile_cont does
    assert full.expected_usd == pytest.approx(expected["full"]["cheap"], abs=1e-6)
    assert rows["cheap", "quick", False].expected_usd == pytest.approx(expected["quick"]["cheap"], abs=1e-6)
    assert rows["cheap", "full", True].expected_usd is None  # overrides: models of its own choosing
    assert rows[NO_PROFILE, "full", False].expected_usd is None  # the profile it ran on is not recorded
    assert rows["gone-profile", "full", False].expected_usd is None  # nothing to price it at any more
    assert [p.profile for p in section.profiles][-1] == NO_PROFILE


def test_an_unreachable_database_leaves_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "postgresql://copilot:s3cret-password@127.0.0.1:1/none?connect_timeout=1"
    monkeypatch.setenv("DATABASE_URL", secret)
    monkeypatch.setenv("EVAL_RESULTS_DIR", str(tmp_path / "results"))
    repo = Repo(tmp_path / "repo")
    repo.commit("feat: a", "2026-12-07T10:00:00+00:00", {"app/a.py": "1\n"})
    assert main(["--repo", str(repo.root), "--until", "2026-12-09", "--from-db"]) == 0
    out = capsys.readouterr().out
    assert "_Not available: the database could not be read (OperationalError)._" in out
    assert "## Weeks" in out and "| 2026-W50 | 1 |" in out
    assert "s3cret-password" not in out and "127.0.0.1:1" not in out
    assert main(["--repo", str(repo.root), "--until", "2026-12-09", "--from-db", "--json"]) == 0
    as_json = capsys.readouterr().out
    assert json.loads(as_json)["cost"] == {"unavailable": "the database could not be read (OperationalError)"}
    assert "s3cret-password" not in as_json and "127.0.0.1:1" not in as_json


async def test_without_since_every_earlier_run_counts(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    async with clean_db.connection() as conn:
        for run_id, created in (("old", "2026-01-05T10:00:00+00:00"), ("late", "2026-12-10T00:00:00+00:00")):
            await conn.execute(
                """INSERT INTO runs (id, input, status, mode, model_profile, cost_usd, created_at)
                   VALUES (%s, 'offer', 'done', 'full', 'cheap', 0.10, %s)""",
                (run_id, created),
            )
    section, _ = await cost(migrated_url, None, date(2026, 12, 9), tmp_path)  # no start: the whole history
    assert {w.week: w.runs for w in section.weeks} == {"2026-W02": 1}  # the run after the window is still out


async def test_without_estimates_the_measured_cost_stands(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with clean_db.connection() as conn:
        await conn.execute(
            """INSERT INTO runs (id, input, status, mode, model_profile, cost_usd, created_at)
               VALUES ('a', 'offer', 'done', 'full', 'cheap', 0.10, '2026-12-07T10:00:00+00:00')"""
        )

    def broken(results: Path) -> Any:
        raise ValueError("a catalog model has no price")

    monkeypatch.setattr("scripts.sdlc_metrics.estimates", broken)
    section, source = await cost(migrated_url, date(2026, 12, 1), date(2026, 12, 9), tmp_path)
    assert source == "no estimates: the cost model could not be built (ValueError)"
    (row,) = section.profiles
    assert (row.runs, row.p50_usd, row.expected_usd) == (1, 0.1, None)
