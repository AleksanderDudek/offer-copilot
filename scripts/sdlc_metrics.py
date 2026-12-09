"""Agentic SDLC metrics (specs/016, ADR 0020): what the repository's history, its eval results and, on request, its
run costs and pull requests say about delivery with agents.

    uv run python scripts/sdlc_metrics.py                          # Markdown on stdout
    uv run python scripts/sdlc_metrics.py --since 2026-12-01 --until 2026-12-09
    uv run python scripts/sdlc_metrics.py --from-db                # + LLM cost from runs (DATABASE_URL)
    uv run python scripts/sdlc_metrics.py --github                 # + pull requests (GITHUB_TOKEN; origin's slug)
    uv run python scripts/sdlc_metrics.py --write                  # replace docs/reports/sdlc-metrics.md

The window is whole UTC days, both ends included. A source that is not asked for, or cannot be read, is named in
the report with the reason, and the command still exits 0; a bad argument exits 2. What each number means and what
it cannot say: docs/agentic-sdlc.md, "Measuring".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
import yaml
from psycopg.rows import dict_row

from agentkit.llm.config import load_models_config
from agentkit.sdlc import read_commits, spec_progress, weekly, window
from agentkit.sdlc.activity import AI_PATTERNS, TEST_PREFIXES, agent_assisted
from agentkit.sdlc.git import git, is_shallow
from agentkit.sdlc.github import SLUG, PrSummary, Unavailable, pull_requests
from agentkit.sdlc.report import (
    NO_PROFILE,
    Cost,
    CostWeek,
    ProfileRunCost,
    SdlcReport,
    Source,
    TrendRow,
    render_markdown,
)
from evals import gate
from scripts.cost_model import (
    FINISHED_STATUSES,
    build_report,
    latest_golden,
    usage_from_evals,
    usage_from_priors,
)

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "docs" / "reports" / "sdlc-metrics.md"
BASELINES = ROOT / "evals" / "baseline"
AI_LOGINS = ("claude",)
# origin on github.com itself (https, with or without credentials, scp-like ssh, ssh://), never a host merely
# containing the name; the slug is GitHub's own form, so it cannot carry search qualifiers or break a table
_GITHUB = re.compile(
    r"^(?:https://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
    rf"(?P<slug>{SLUG.pattern}?)(?:\.git)?/?$"
)


def results_dir() -> Path:
    return Path(os.environ.get("EVAL_RESULTS_DIR") or ROOT / "evals" / "results")


# ---- eval trend --------------------------------------------------------------------------------------------------


def _stamp(day: date) -> str:
    """The ``created_at`` stamp of a result (``YYYYmmddTHHMMSSZ``) at 00:00 UTC of ``day``."""
    return f"{day:%Y%m%d}T000000Z"


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def eval_trend(results: Path, baselines: Path, until: date) -> list[TrendRow]:
    """One row per baseline file and check, over the results the gate would compare with it (``gate.matches``),
    created before the end of ``until`` (UTC), oldest first."""
    _, end = window(None, until)
    loaded = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(results.glob("*.json"))]
    loaded = sorted(
        (r for r in loaded if str(r.get("created_at", "")) < _stamp(end.date())),
        key=lambda r: str(r.get("created_at", "")),
    )
    rows = []
    for path in sorted(baselines.glob("*.json")):
        baseline = json.loads(path.read_text(encoding="utf-8"))
        series = [r for r in loaded if gate.matches(r, baseline)]
        newest = series[-1] if series else None
        # one verdict per check, in order: a metric may carry a min check and a max check of its own
        verdicts = gate.check(baseline, newest) if newest else [None] * len(baseline["checks"])
        for c, verdict in zip(baseline["checks"], verdicts, strict=True):
            raw = [_number(gate.resolve(r, c["metric"])) for r in series]
            values = [v for v in raw if v is not None]
            best, worst = (max, min) if "min" in c else (min, max)
            rows.append(
                TrendRow(
                    baseline=path.stem,
                    metric=c["metric"],
                    bound=f"≥ {c['min']}" if "min" in c else f"≤ {c['max']}",
                    n=len(values),
                    missing=len(series) - len(values),
                    first=values[0] if values else None,
                    latest=raw[-1] if raw else None,  # the newest result's own value, as the check judges it
                    best=best(values) if values else None,
                    worst=worst(values) if values else None,
                    latest_ok=bool(verdict["ok"]) if verdict else None,
                )
            )
    return rows


# ---- cost --------------------------------------------------------------------------------------------------------

_WINDOW = "created_at < %(end)s AND (%(start)s::timestamptz IS NULL OR created_at >= %(start)s)"
WEEKS_SQL = f"""
    SELECT to_char(date_trunc('week', created_at AT TIME ZONE 'UTC'), 'IYYY-"W"IW') AS week,
           count(*) AS runs, coalesce(sum(cost_usd), 0) AS total, avg(cost_usd) AS mean
    FROM runs WHERE {_WINDOW}
    GROUP BY 1 ORDER BY 1"""
PROFILES_SQL = f"""
    SELECT model_profile AS profile, mode, model_overrides <> '{{}}'::jsonb AS overridden, count(*) AS runs,
           percentile_cont(0.5) WITHIN GROUP (ORDER BY cost_usd) AS p50,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY cost_usd) AS p95
    FROM runs WHERE status = ANY(%(finished)s) AND {_WINDOW}
    GROUP BY 1, 2, 3"""


CONNECT_TIMEOUT_S = 10
STATEMENT_TIMEOUT_MS = 30_000


def estimates(results: Path) -> tuple[dict[str, dict[str, float]], str]:
    """The cost model's estimate per run, by mode and profile name (``default``: no profile), and where the usage
    came from: full runs priced on the latest golden result's usage, or the priors without one; quick runs on the
    priors. A profile no longer in the config has no estimate."""
    cfg = load_models_config(ROOT / "config" / "models.yaml")
    path, note = latest_golden(results)
    full = usage_from_evals(path) if path else None
    if full and full.runs and path:
        source = f"full runs priced on {path.name}" + (f" ({note})" if note else "")
    else:
        full, source = usage_from_priors("full"), "full runs priced on the priors in config/cost_model.yaml"
    usage = {"full": full, "quick": usage_from_priors("quick")}
    table = {mode: {p.profile: p.per_run for p in build_report(u, cfg).profiles} for mode, u in usage.items()}
    return table, f"{source}; quick runs on the priors"


def _money(x: Any) -> float | None:
    return None if x is None else round(float(x), 6)


async def cost(conninfo: str, since: date | None, until: date, results: Path) -> tuple[Cost, str]:
    """The cost section, and where its estimates came from."""
    start, end = window(since, until)
    params = {"start": start, "end": end, "finished": list(FINISHED_STATUSES)}
    # a report reads: a read-only session with a time limit, so it cannot change or hold up a production database
    async with await psycopg.AsyncConnection.connect(
        conninfo,
        row_factory=dict_row,
        connect_timeout=CONNECT_TIMEOUT_S,
        options=f"-c default_transaction_read_only=on -c statement_timeout={STATEMENT_TIMEOUT_MS}",
    ) as conn:
        weeks = await (await conn.execute(WEEKS_SQL, params)).fetchall()
        groups = await (await conn.execute(PROFILES_SQL, params)).fetchall()
    try:
        expected, source = estimates(results)
    except (
        ValueError,
        KeyError,
        OSError,
        yaml.YAMLError,
    ) as exc:  # the measured cost stands without estimates
        expected, source = {}, f"no estimates: the cost model could not be built ({type(exc).__name__})"
    profiles = [
        ProfileRunCost(
            profile=g["profile"] or NO_PROFILE,
            mode=g["mode"],
            overridden=bool(g["overridden"]),
            runs=int(g["runs"]),
            p50_usd=_money(g["p50"]),
            p95_usd=_money(g["p95"]),
            # the profile a run with no name or with overrides actually priced at is not recorded
            expected_usd=(
                None
                if g["overridden"] or g["profile"] is None
                else _money(expected.get(g["mode"], {}).get(g["profile"]))
            ),
        )
        for g in groups
    ]
    return Cost(
        weeks=[
            CostWeek(w["week"], int(w["runs"]), _money(w["total"]) or 0.0, _money(w["mean"])) for w in weeks
        ],
        profiles=sorted(profiles, key=lambda p: (p.profile == NO_PROFILE, p.profile, p.mode, p.overridden)),
    ), source


async def cost_section(args: argparse.Namespace) -> tuple[Cost | Unavailable, Source]:
    if not args.from_db:
        return Unavailable("not asked for (--from-db)"), Source(
            "Postgres runs", False, "not asked for (--from-db)"
        )
    url = os.environ.get("DATABASE_URL")
    if not url:  # never Settings' default address: the report would describe some other database
        reason = "DATABASE_URL is not set"
        return Unavailable(reason), Source("Postgres runs", False, reason)
    try:
        section, estimate = await cost(url, args.since, args.until, results_dir())
    except (psycopg.Error, OSError) as exc:  # the type only: the URL holds a password
        reason = f"the database could not be read ({type(exc).__name__})"
        return Unavailable(reason), Source("Postgres runs", False, reason)
    runs = sum(w.runs for w in section.weeks)
    return section, Source("Postgres runs", True, f"{runs} runs created in the window; estimates: {estimate}")


# ---- pull requests -----------------------------------------------------------------------------------------------


def origin_slug(repo: Path) -> str | None:
    try:
        url = git(repo, "remote", "get-url", "origin").strip()
    except subprocess.CalledProcessError:  # no origin
        return None
    m = _GITHUB.match(url)
    return m.group("slug") if m else None


async def pulls_section(args: argparse.Namespace, first_day: date) -> tuple[PrSummary | Unavailable, Source]:
    if args.github is None:
        reason = "not asked for (--github)"
        return Unavailable(reason), Source("GitHub pull requests", False, reason)
    slug = args.github or origin_slug(args.repo)
    if not slug:
        reason = "origin is not a github.com repository: pass --github owner/repo"
        return Unavailable(reason), Source("GitHub pull requests", False, reason)
    async with httpx.AsyncClient() as client:
        result = await pull_requests(
            slug,
            os.environ.get("GITHUB_TOKEN"),
            args.since or first_day,
            args.until,
            tuple(args.ai_login),
            client,
        )
    if isinstance(result, Unavailable):
        return result, Source("GitHub pull requests", False, f"{slug}: {result.reason}")
    return result, Source("GitHub pull requests", True, f"{slug}, AI reviewers {', '.join(args.ai_login)}")


# ---- the report --------------------------------------------------------------------------------------------------


def _shown(path: Path, repo: Path) -> str:
    """A path as the report shows it: relative to the repository, never a machine's absolute path."""
    try:
        return path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return "EVAL_RESULTS_DIR"


async def collect(args: argparse.Namespace) -> SdlcReport:
    repo: Path = args.repo
    commits = read_commits(repo, args.since, args.until)
    shallow = is_shallow(repo)
    patterns = tuple(args.ai_pattern)
    specs = spec_progress(repo, commits)
    first_day = commits[0].committed.date() if commits else args.until
    merges = sum(1 for c in commits if c.merge)
    pulls, pulls_source = await pulls_section(args, first_day)
    results = results_dir()
    if results.is_dir():
        trend: list[TrendRow] | Unavailable = eval_trend(results, BASELINES, args.until)
        trend_source = Source(
            "eval results",
            True,
            f"{_shown(results, repo)}, {len(list(results.glob('*.json')))} files, against evals/baseline/",
        )
    else:
        trend = Unavailable(f"no results directory ({_shown(results, repo)})")
        trend_source = Source("eval results", False, trend.reason)
    cost, cost_source = await cost_section(args)
    return SdlcReport(
        generated_at=args.generated_at or datetime.now(UTC).replace(microsecond=0),
        since=args.since,
        until=args.until,
        commits=sum(1 for c in commits if not c.merge),
        agent_assisted=sum(1 for c in commits if not c.merge and agent_assisted(c, patterns)),
        specs=specs,
        weeks=weekly(commits, patterns, TEST_PREFIXES),
        partial_history=shallow,
        pulls=pulls,
        trend=trend,
        cost=cost,
        sources=[
            Source(
                "git history",
                True,
                f"{len(commits)} commits, {merges} of them merges (not counted in the summary); "
                f"agent patterns {', '.join(patterns)} in Co-Authored-By"
                + ("; a shallow clone: the history is incomplete" if shallow else ""),
            ),
            Source("specs/", True, f"{len(specs)} specs"),
            pulls_source,
            trend_source,
            cost_source,
        ],
    )


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not a date (YYYY-MM-DD)") from exc


def _moment(value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not an ISO 8601 time") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def parse(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", type=_day, help="first UTC day of the window (default: the first commit)")
    ap.add_argument("--until", type=_day, help="last UTC day of the window (default: today, UTC)")
    ap.add_argument(
        "--github",
        nargs="?",
        const="",
        default=None,
        metavar="OWNER/REPO",
        help="add merged pull requests (GITHUB_TOKEN); without a value, origin's github.com slug",
    )
    ap.add_argument(
        "--ai-login", action="append", help="an AI reviewer's GitHub login (repeatable; default claude)"
    )
    ap.add_argument(
        "--ai-pattern",
        action="append",
        help="text that marks an agent in Co-Authored-By (repeatable; replaces the default claude, copilot, codex, "
        "cursor)",
    )
    ap.add_argument("--from-db", action="store_true", help="add LLM cost from runs (DATABASE_URL)")
    ap.add_argument("--json", action="store_true", help="print the report's data as JSON")
    ap.add_argument("--write", action="store_true", help=f"replace {REPORT.relative_to(ROOT)}")
    ap.add_argument(
        "--generated-at", type=_moment, help="pin the generation time (ISO 8601), for a stable output"
    )
    ap.add_argument("--repo", type=Path, default=ROOT, help="the repository to measure (default: this one)")
    args = ap.parse_args(argv)
    if args.github and not SLUG.fullmatch(args.github):
        ap.error(f"--github {args.github!r} is not owner/repo")
    if any(not p.strip() for p in args.ai_pattern or []) or any(not p.strip() for p in args.ai_login or []):
        ap.error(
            "--ai-pattern and --ai-login need a value: an empty one would match every co-author or reviewer"
        )
    try:
        git(args.repo, "rev-parse", "--git-dir")
    except (subprocess.CalledProcessError, OSError):
        ap.error(f"--repo {args.repo} is not a git repository")
    # --generated-at pins the whole output: the window's default end with it
    args.until = args.until or (args.generated_at or datetime.now(UTC)).astimezone(UTC).date()
    if args.since and args.since > args.until:
        ap.error("--since is after --until")
    args.ai_login = args.ai_login or list(AI_LOGINS)
    args.ai_pattern = args.ai_pattern or list(AI_PATTERNS)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    report = asyncio.run(collect(args))
    markdown = render_markdown(report)
    if args.write:
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(markdown, encoding="utf-8")
        print(f"wrote {REPORT.relative_to(ROOT)}", file=sys.stderr)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    elif not args.write:
        print(markdown, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
