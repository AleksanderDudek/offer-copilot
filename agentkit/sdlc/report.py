"""The SDLC metrics report: every section as data (``SdlcReport``), rendered to Markdown deterministically — rows
sorted, numbers rounded, an unavailable section shown with its reason. The eval-trend and cost rows are plain data,
so the renderer does not know which application produced them."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from statistics import median
from typing import Any

from agentkit.sdlc.activity import CODE_SUFFIXES, Week
from agentkit.sdlc.github import PrSummary, Unavailable
from agentkit.sdlc.specs import SpecProgress

NO_PROFILE = "server default (not recorded)"
PARTIAL = "**Partial:** this is a shallow clone, so the history before its first commit is missing here."


@dataclass(frozen=True)
class Source:
    name: str
    used: bool
    detail: str


@dataclass(frozen=True)
class TrendRow:
    baseline: str  # the baseline file's name: golden and golden-smoke are separate rows
    metric: str
    bound: str  # "≥ 0.85" or "≤ 0"
    n: int  # results that gave a number for the metric
    missing: int  # matching results without one
    first: float | None
    latest: float | None  # the newest result's value; None when it has none ("missing")
    best: float | None
    worst: float | None
    latest_ok: bool | None  # the newest matching result meets the check; None: no result at all


@dataclass(frozen=True)
class CostWeek:
    week: str
    runs: int
    total_usd: float
    mean_usd: float | None


@dataclass(frozen=True)
class ProfileRunCost:
    """Cost of one finished run for a model profile and mode. (``scripts/cost_model.py`` has a ``ProfileCost``:
    the estimate for a profile, which ``expected_usd`` carries.)"""

    profile: str  # NO_PROFILE when the run named none
    mode: str
    overridden: bool  # runs with model overrides: their own row, no estimate
    runs: int
    p50_usd: float | None
    p95_usd: float | None
    expected_usd: float | None


@dataclass(frozen=True)
class Cost:
    weeks: list[CostWeek]
    profiles: list[ProfileRunCost]


@dataclass
class SdlcReport:
    generated_at: datetime
    since: date | None
    until: date
    commits: int
    agent_assisted: int
    specs: list[SpecProgress]
    weeks: list[Week]
    pulls: PrSummary | Unavailable
    trend: list[TrendRow] | Unavailable
    cost: Cost | Unavailable
    partial_history: bool = False  # a shallow clone: specs and weeks undercount
    sources: list[Source] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Plain data for ``--json``: the derived values (done, lead time, shares) included, an unavailable section
        as ``{"unavailable": reason}``, dates as ISO strings."""

        def section(value: Any) -> Any:
            if isinstance(value, Unavailable):
                return {"unavailable": value.reason}
            if isinstance(value, list):
                return [asdict(v) for v in value]
            return asdict(value)

        def iso(value: datetime | None) -> str | None:
            return value.isoformat() if value else None

        return {
            "generated_at": self.generated_at.isoformat(),
            "since": self.since.isoformat() if self.since else None,
            "until": self.until.isoformat(),
            "commits": self.commits,
            "agent_assisted": self.agent_assisted,
            "specs": [
                {
                    **asdict(s),
                    "started": iso(s.started),
                    "done_at": iso(s.done_at),
                    "done": s.done,
                    "status_not_set": s.status_not_set,
                    "lead_time_hours": s.lead_time_hours,
                }
                for s in self.specs
            ],
            "weeks": [
                {**asdict(w), "agent_share": w.agent_share, "test_share": w.test_share} for w in self.weeks
            ],
            "pulls": (
                {**asdict(self.pulls), "ai_review_share": self.pulls.ai_review_share}
                if isinstance(self.pulls, PrSummary)
                else section(self.pulls)
            ),
            "trend": section(self.trend),
            "cost": section(self.cost),
            "partial_history": self.partial_history,
            "sources": [asdict(s) for s in self.sources],
        }


NOT_SAID = """\
- **A co-author trailer marks a commit as made with an agent, not who wrote which line.** A share of 100 % means
  every commit was agent-assisted, not that no person wrote or reviewed the code.
- **Lead time includes waiting.** A spec's lead time runs from its first commit to the commit that ticked its last
  task, whatever happened in between; a spec written in the same commit as its code shows "same commit".
- **One history is not a baseline.** Compare a team with itself over time, not with another team.
- **Review findings are counted from trailers** (`Review-Accepted`, `Review-Rejected`) on review-fix commits. Most
  review fixes made before the convention (it began with spec 015's second review) did not record them; they are
  shown as not recorded, never as zero.
- **Development tools' own spend** (Claude Code, Copilot) is not in the repository: take it from the provider's usage
  export.
"""


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.0f} %"


def _num(x: float | None, digits: int = 1) -> str:
    return "—" if x is None else f"{x:.{digits}f}"


def _usd(x: float | None) -> str:
    return "—" if x is None else f"${x:.4f}" if x < 1 else f"${x:,.2f}"


def _paced(s: SpecProgress) -> bool:
    """Done over more than one commit: a spec written with its code says nothing about pace."""
    return s.lead_time_hours is not None and not s.same_commit


def lead_time(s: SpecProgress) -> str:
    hours = s.lead_time_hours
    if hours is None or s.started is None or s.done_at is None:
        return "—"
    if s.same_commit:
        return "same commit"
    minutes = (s.done_at - s.started).total_seconds() / 60
    if minutes < 60:
        return f"{minutes:.0f} min"
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} d"


def _status(s: SpecProgress) -> str:
    if s.status_not_set:
        return "tasks done, status not set"
    if s.done:
        return "implemented"
    return f"in progress ({s.status})" if s.status else "in progress"


def findings(s: SpecProgress) -> str:
    """ "no review fix", "not recorded", "a / r", or "a / r (k of n fixes recorded)"."""
    if not s.review_fixes:
        return "no review fix"
    if not s.review_recorded:
        return "not recorded"
    counts = f"{s.review_accepted} / {s.review_rejected}"
    if s.review_recorded < s.review_fixes:
        return f"{counts} ({s.review_recorded} of {s.review_fixes} fixes recorded)"
    return counts


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return out


def _unavailable(section: object) -> list[str] | None:
    return [f"_Not available: {section.reason}._", ""] if isinstance(section, Unavailable) else None


def _summary(r: SdlcReport) -> list[str]:
    done = [s for s in r.specs if s.done]
    leads = [s.lead_time_hours for s in done if _paced(s) and s.lead_time_hours is not None]
    recorded = [s for s in r.specs if s.review_recorded]
    unrecorded = sum(1 for s in r.specs if s.review_fixes and not s.review_recorded)
    lines = [
        *([f"- {PARTIAL}"] if r.partial_history else []),
        f"- **Commits:** {r.commits}, of which {r.agent_assisted} agent-assisted "
        f"({_pct(r.agent_assisted / r.commits if r.commits else None)}).",
        f"- **Specs:** {len(done)} of {len(r.specs)} done; median lead time "
        f"{_num(median(leads) if leads else None)} h over {_n(len(leads), 'spec')} not written with their code.",
        f"- **Review findings:** {sum(s.review_accepted or 0 for s in recorded)} accepted and "
        f"{sum(s.review_rejected or 0 for s in recorded)} rejected in {_n(len(recorded), 'spec')} that recorded "
        f"them; {_n(unrecorded, 'spec')} with review fixes did not record them.",
    ]
    if isinstance(r.trend, list):
        measured = [t for t in r.trend if t.latest_ok is not None]
        met = sum(1 for t in measured if t.latest_ok)
        lines.append(
            f"- **Evals:** {met} of {_n(len(measured), 'gate check')} with a result met by their newest one; "
            f"{_n(len(r.trend) - len(measured), 'check')} with no result in the window."
        )
    if isinstance(r.cost, Cost):
        total = sum(w.total_usd for w in r.cost.weeks)
        runs = sum(w.runs for w in r.cost.weeks)
        lines.append(f"- **LLM cost:** {_usd(total)} over {runs} runs.")
    return lines


def _specs(r: SdlcReport) -> list[str]:
    rows = [
        [
            f"`{s.slug}`",
            _status(s),
            f"{s.tasks_done}/{s.tasks_total}",
            str(s.commits),
            lead_time(s),
            str(s.review_fixes),
            findings(s),
        ]
        for s in r.specs
    ]
    return [
        "## Specs",
        "",
        "Status, tasks and lead time come from the whole history; commits and review fixes from the window.",
        "",
        *([PARTIAL, ""] if r.partial_history else []),
        *_table(
            [
                "Spec",
                "Status",
                "Tasks",
                "Commits",
                "Lead time",
                "Review fixes",
                "Findings accepted / rejected",
            ],
            rows,
        ),
        "",
        "Commits count subjects naming the spec (`spec NNN`); early specs were committed under stage names.",
        "",
    ]


def _weeks(r: SdlcReport) -> list[str]:
    suffixes = ", ".join(f"`{s}`" for s in sorted(CODE_SUFFIXES))
    return [
        "## Weeks",
        "",
        *([PARTIAL, ""] if r.partial_history else []),
        *_table(
            [
                "Week (UTC)",
                "Commits",
                "Agent-assisted",
                "Code lines added",
                "Test lines added",
                "Tests share",
            ],
            [
                [
                    w.week,
                    str(w.commits),
                    _pct(w.agent_share),
                    str(w.code_lines),
                    str(w.test_lines),
                    _pct(w.test_share),
                ]
                for w in r.weeks
            ],
        ),
        "",
        f"Merge commits are skipped; lines count {suffixes} files.",
        "",
    ]


def _pulls(r: SdlcReport) -> list[str]:
    out = ["## Pull requests", ""]
    if (reason := _unavailable(r.pulls)) is not None:
        return out + reason
    assert isinstance(r.pulls, PrSummary)
    p = r.pulls
    out += _table(
        [
            "Merged",
            "Lead time p50",
            "Lead time p90",
            "AI-reviewed",
            "AI threads addressed",
            "AI threads open",
        ],
        [
            [
                str(p.merged),
                f"{_num(p.lead_time_p50_h)} h",
                f"{_num(p.lead_time_p90_h)} h",
                f"{p.ai_reviewed} ({_pct(p.ai_review_share)})",
                str(p.ai_threads_addressed),
                str(p.ai_threads_open),
            ]
        ],
    )
    out += [
        "",
        "Pull requests merged in the window. Lead time runs from a pull request's first commit to its merge. A "
        "thread is addressed when it was resolved or the code under it changed (outdated).",
    ]
    if p.not_read:
        out.append(
            f"**{p.not_read} merged pull requests were not read:** GitHub's search returns 1000 at most."
        )
    if p.truncated:
        out.append(
            f"**{p.truncated} pull requests had more reviews, comments or threads than were read**: their AI "
            "review may be undercounted."
        )
    return [*out, ""]


def _trend(r: SdlcReport) -> list[str]:
    out = ["## Eval trend", ""]
    if (reason := _unavailable(r.trend)) is not None:
        return out + reason
    assert isinstance(r.trend, list)

    def ok(t: TrendRow) -> str:
        return "no result" if t.latest_ok is None else "yes" if t.latest_ok else "**no**"

    out += _table(
        [
            "Baseline",
            "Metric",
            "Bound",
            "Results",
            "Missing",
            "First",
            "Newest",
            "Best",
            "Worst",
            "Newest meets it",
        ],
        [
            [
                t.baseline,
                f"`{t.metric}`",
                t.bound,
                str(t.n),
                str(t.missing),
                _num(t.first, 3),
                "missing" if t.latest is None and t.latest_ok is not None else _num(t.latest, 3),
                _num(t.best, 3),
                _num(t.worst, 3),
                ok(t),
            ]
            for t in r.trend
        ],
    )
    return [
        *out,
        "",
        "Results created before the window ends, chosen by the gate's own rule (`evals.gate.matches`: the baseline's "
        "kind and filters, no private runs). Newest is the newest result's value, the one the gate judges; first, "
        "best and worst are over the results that gave a number.",
        "",
    ]


def _cost(r: SdlcReport) -> list[str]:
    out = ["## LLM cost", ""]
    if (reason := _unavailable(r.cost)) is not None:
        return out + reason
    assert isinstance(r.cost, Cost)
    out += _table(
        ["Week (UTC)", "Runs", "Total", "Per run"],
        [[w.week, str(w.runs), _usd(w.total_usd), _usd(w.mean_usd)] for w in r.cost.weeks],
    )
    out += ["", "Every run created in the window, whatever its status.", ""]
    out += _table(
        ["Profile", "Mode", "Finished runs", "p50 per run", "p95 per run", "Cost model estimate"],
        [
            [
                f"{p.profile} + overrides" if p.overridden else p.profile,
                p.mode,
                str(p.runs),
                _usd(p.p50_usd),
                _usd(p.p95_usd),
                _usd(p.expected_usd),
            ]
            for p in r.cost.profiles
        ],
    )
    return [
        *out,
        "",
        f'Finished runs reached a decision or ended. "{NO_PROFILE}" ran on whatever `MODEL_PROFILE` the server had '
        "then, and a run with model overrides on models of its own choosing: neither gets an estimate. The estimate "
        "is `scripts/cost_model.py` (docs/cost-model.md).",
        "",
    ]


def render_markdown(r: SdlcReport) -> str:
    window = f"{r.since.isoformat() if r.since else 'the first commit'} to {r.until.isoformat()} (UTC)"
    lines = [
        "# Agentic SDLC metrics",
        "",
        f"Generated by `scripts/sdlc_metrics.py` at {r.generated_at.isoformat(timespec='seconds')} for {window}. "
        'Do not edit: run it again with `--write`. What each number means: docs/agentic-sdlc.md, "Measuring".',
        "",
        "## Sources",
        "",
        *_table(
            ["Source", "Used", "Detail"], [[s.name, "yes" if s.used else "no", s.detail] for s in r.sources]
        ),
        "",
        "## Summary",
        "",
        *_summary(r),
        "",
        *_specs(r),
        *_weeks(r),
        *_pulls(r),
        *_trend(r),
        *_cost(r),
        "## What these numbers cannot say",
        "",
        NOT_SAID,
    ]
    return "\n".join(lines)
