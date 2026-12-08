"""Shared evaluation machinery: golden set, in-process runs, metrics, results and the markdown report.

Runs use the real stack (MCP servers over stdio, the configured database and knowledge graph, the model
router) with ``auto_approve=False``, so nothing is written to the tracker.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field

from agentkit.llm import BudgetExceededError, budget_scope, get_structured, summarize_usage
from agentkit.prompts import load_prompt
from app.config import ROOT, get_settings
from app.graph.builder import build_graph
from app.graph.checkpoint import make_serde
from app.graph.state import GraphContext
from app.guardrails.pii import pii_scope
from app.mcp_client import MCPToolGateway, connections_from_settings
from app.models.schemas import MatchReport, UsageRecord
from kg.taxonomy import Taxonomy, load_taxonomy, norm

GOLDEN_DIR = ROOT / "evals" / "golden"
# EVAL_RESULTS_DIR: write results (and the report) elsewhere — CI uses a fresh directory so the gate only ever
# sees what this job produced, never a results file committed in the PR.
RESULTS_DIR = Path(os.environ.get("EVAL_RESULTS_DIR") or ROOT / "evals" / "results")
REPORT = RESULTS_DIR / "report.md" if os.environ.get("EVAL_RESULTS_DIR") else ROOT / "evals" / "report.md"

THRESHOLDS = {"extraction_f1": 0.85, "status_accuracy": 0.8, "grounding": 0.95, "coverage": 0.8}


# ---- golden set ---------------------------------------------------------------------------------


@dataclass
class GoldenCase:
    id: str
    title: str
    language: str
    offer_text: str
    required: list[str]
    nice_to_have: list[str]
    statuses: dict[str, str]
    optional: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)


def load_golden(
    directory: Path = GOLDEN_DIR, only: Sequence[str] | None = None, private: bool = False
) -> list[GoldenCase]:
    """The public cases (labelled against the demo profile), or with ``private`` only ``<directory>/private/*.yaml``:
    real offers, git-ignored, labelled against the user's real profile, so the two sets never run together."""
    paths = sorted((directory / "private" if private else directory).glob("*.yaml"))
    cases: list[GoldenCase] = []
    seen: set[str] = set()
    for path in paths:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        exp = raw["expected"]
        case = GoldenCase(
            id=raw["id"],
            title=raw["title"],
            language=raw.get("language", "en"),
            offer_text=raw["offer_text"],
            required=list(exp["required"]),
            nice_to_have=list(exp.get("nice_to_have", [])),
            statuses=dict(exp["statuses"]),
            optional=list(exp.get("optional") or []),
            gaps=list(exp.get("gaps") or []),
        )
        if case.id in seen:
            raise ValueError(f"golden case id {case.id!r} is used twice ({path.name})")
        seen.add(case.id)
        if not only or case.id in only:
            cases.append(case)
    return cases


def taxonomy() -> Taxonomy:
    return load_taxonomy(get_settings().taxonomy_path)


def canon(name: str, tax: Taxonomy) -> str:
    return norm(tax.resolve_name(name) or name)


# ---- metrics ------------------------------------------------------------------------------------


def extraction_scores(case: GoldenCase, extracted: list[str], tax: Taxonomy) -> dict[str, float]:
    expected = {canon(x, tax) for x in [*case.required, *case.nice_to_have]}
    optional = {canon(x, tax) for x in case.optional}
    got = {canon(x, tax) for x in extracted} - optional
    tp = len(got & expected)
    precision = tp / len(got) if got else 0.0
    recall = tp / len(expected) if expected else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1}


def status_scores(case: GoldenCase, match: MatchReport | None, tax: Taxonomy) -> dict[str, Any]:
    """Accuracy over every expected requirement (a requirement the extractor missed counts as wrong)."""
    found: dict[str, str] = {}
    if match is not None:
        for r in match.requirements:
            for key in (r.requirement, r.canonical or ""):
                if key:
                    found.setdefault(canon(key, tax), r.status)
    rows = []
    for skill, expected in case.statuses.items():
        got = found.get(canon(skill, tax))
        rows.append({"skill": skill, "expected": expected, "got": got, "ok": got == expected})
    correct = sum(r["ok"] for r in rows)
    transferable = [r for r in rows if r["expected"] == "transferable"]
    return {
        "accuracy": correct / len(rows) if rows else 0.0,
        "transferable_accuracy": (sum(r["ok"] for r in transferable) / len(transferable))
        if transferable
        else None,
        "rows": rows,
    }


def mentions(text: str, *names: str | None) -> bool:
    low = text.casefold()
    return any(n and re.search(rf"(?<!\w){re.escape(n.casefold())}(?!\w)", low) for n in names)


def coverage_score(match: MatchReport | None, cv: str) -> float | None:
    """Share of requirements the profile has (direct/transferable) that the CV refers to."""
    if match is None or not cv:
        return None
    have = [r for r in match.requirements if r.status != "missing"]
    if not have:
        return None
    hit = [
        r
        for r in have
        if mentions(cv, r.requirement, r.canonical, *(r.graph_path.nodes[1:2] if r.graph_path else []))
    ]
    return len(hit) / len(have)


class ClaimVerdict(BaseModel):
    claim: str
    supported: bool
    source: str = Field(default="", description="Short quote from the source material, or empty.")


class JudgeVerdict(BaseModel):
    claims: list[ClaimVerdict]


async def judge_grounding(
    cv: str, sources: str, *, profile: str | None, overrides: dict[str, str] | None
) -> tuple[float | None, list[dict[str, Any]], list[UsageRecord]]:
    if not cv.strip():
        return None, [], []
    with pii_scope():  # the CV and its sources are the candidate's personal data
        res = await get_structured("judge", JudgeVerdict, overrides=overrides, profile=profile).ainvoke(
            lambda provider: [
                SystemMessage(content=load_prompt("judge", provider)),
                HumanMessage(
                    content=f"<source_material>\n{sources}\n</source_material>\n\n<cv>\n{cv}\n</cv>"
                ),
            ]
        )
    claims = res.value.claims
    score = sum(c.supported for c in claims) / len(claims) if claims else None
    return score, [c.model_dump() for c in claims if not c.supported], res.usage


# ---- running ------------------------------------------------------------------------------------


@dataclass
class CaseResult:
    case_id: str
    ok: bool
    error: str | None = None
    extraction: dict[str, float] = field(default_factory=dict)
    status: dict[str, Any] = field(default_factory=dict)
    grounding: float | None = None
    unsupported_claims: list[dict[str, Any]] = field(default_factory=list)
    coverage: float | None = None
    overall_score: int | None = None
    review_rounds: int = 0
    cost_usd: float = 0.0
    latency_s: float = 0.0
    usage: dict[str, Any] = field(default_factory=dict)
    usage_records: list[dict[str, Any]] = field(default_factory=list)


class Runner:
    """Runs golden cases through the real graph (MCP over stdio, configured DB) inside one gateway."""

    def __init__(self, *, stop_after_matching: bool = False) -> None:
        self.settings = get_settings()
        self.stop_after_matching = stop_after_matching
        self.tools: MCPToolGateway | None = None

    async def __aenter__(self) -> Runner:
        self.tools = MCPToolGateway(connections_from_settings(self.settings))
        await self.tools.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self.tools:
            await self.tools.close()

    async def run(
        self,
        case: GoldenCase,
        *,
        profile: str | None = None,
        overrides: dict[str, str] | None = None,
        retrieval_mode: str = "graph",
        judge: bool = True,
        judge_profile: str | None = None,
        judge_model: str | None = None,
        max_cost: float | None = None,
    ) -> CaseResult:
        assert self.tools is not None
        graph = build_graph(
            InMemorySaver(serde=make_serde()),
            interrupt_before=["writer"] if self.stop_after_matching else None,
        )
        run_id = f"eval-{case.id}-{uuid.uuid4().hex[:6]}"
        config: Any = {
            "configurable": {"thread_id": run_id},
            "recursion_limit": self.settings.graph_recursion_limit,
        }
        state = {
            "run_id": run_id,
            "input": case.offer_text,
            "model_overrides": overrides or {},
            "model_profile": profile,
            "options": {"retrieval_mode": retrieval_mode, "auto_approve": False},
        }
        started = time.monotonic()
        tax = taxonomy()
        try:
            with budget_scope(max_cost if max_cost is not None else self.settings.max_cost_per_run_usd):
                out = await graph.ainvoke(
                    state,
                    config,
                    context=GraphContext(
                        tools=self.tools, matching_batch_size=self.settings.matching_batch_size
                    ),
                )
        except BudgetExceededError as exc:
            return CaseResult(case.id, ok=False, error=str(exc), latency_s=time.monotonic() - started)
        except Exception as exc:
            return CaseResult(
                case.id,
                ok=False,
                error=f"{type(exc).__name__}: {str(exc)[:500]}",
                latency_s=time.monotonic() - started,
            )
        latency = time.monotonic() - started
        usage: list[UsageRecord] = list(out.get("usage", []))
        result = CaseResult(case.id, ok=not out.get("error"), error=out.get("error"), latency_s=latency)
        offer, match, draft = out.get("offer"), out.get("match"), out.get("draft")
        if offer is not None:
            result.extraction = extraction_scores(
                case, [r.name for r in [*offer.required_skills, *offer.nice_to_have]], tax
            )
        result.status = status_scores(case, match, tax)
        result.overall_score = match.overall_score if match else None
        result.review_rounds = out.get("review_rounds", 0)
        if draft is not None:
            result.coverage = coverage_score(match, draft.cv_markdown)
            if judge:
                sources = (
                    (out.get("profile_cv") or "")
                    + "\n\n"
                    + "\n\n".join(f"[{e.heading}]\n{e.text}" for e in out.get("evidence", []))
                )
                try:
                    score, unsupported, judge_usage = await judge_grounding(
                        draft.cv_markdown,
                        sources,
                        profile=judge_profile or profile,
                        overrides={"judge": judge_model} if judge_model else None,
                    )
                    result.grounding, result.unsupported_claims = score, unsupported
                    usage += judge_usage
                except Exception as exc:
                    result.error = f"judge failed: {type(exc).__name__}: {str(exc)[:200]}"
        result.usage = summarize_usage(usage)
        result.usage_records = [u.model_dump(mode="json") for u in usage]
        result.cost_usd = result.usage["total"]["cost_usd"]
        return result


# ---- aggregation & reporting ------------------------------------------------------------------------


def _mean(xs: list[float | None]) -> float | None:
    vals = [x for x in xs if x is not None]
    return statistics.fmean(vals) if vals else None


def p95(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, round(0.95 * (len(s) - 1)))]


def aggregate(results: list[CaseResult]) -> dict[str, Any]:
    ok = [r for r in results if r.ok]
    return {
        "cases": len(results),
        "failed": len(results) - len(ok),
        "extraction_precision": _mean([r.extraction.get("precision") for r in ok]),
        "extraction_recall": _mean([r.extraction.get("recall") for r in ok]),
        "extraction_f1": _mean([r.extraction.get("f1") for r in ok]),
        "status_accuracy": _mean([r.status.get("accuracy") for r in ok]),
        "transferable_accuracy": _mean([r.status.get("transferable_accuracy") for r in ok]),
        "grounding": _mean([r.grounding for r in ok]),
        "coverage": _mean([r.coverage for r in ok]),
        "cost_per_run_usd": _mean([r.cost_usd for r in results]),
        "total_cost_usd": sum(r.cost_usd for r in results),
        "latency_p50_s": statistics.median([r.latency_s for r in results]) if results else None,
        "latency_p95_s": p95([r.latency_s for r in results]),
    }


def save(kind: str, meta: dict[str, Any], payload: dict[str, Any]) -> Path:
    """A private run goes to ``results/private/`` (git-ignored): it holds real offers' results, so it stays out of
    ``evals/report.md``, the dashboard (both read only ``results/*.json``) and the gate."""
    private = bool(meta.get("private"))
    directory = RESULTS_DIR / "private" if private else RESULTS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{stamp}-{kind}.json"
    path.write_text(
        json.dumps(
            {"kind": kind, "created_at": stamp, "meta": meta, **payload},
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )
    if not private:
        write_report()
    return path


def fmt(x: Any, pct: bool = False, money: bool = False) -> str:
    if x is None:
        return "–"
    if money:
        return f"${x:.4f}"
    if pct:
        return f"{x * 100:.0f}%"
    if isinstance(x, float):
        return f"{x:.2f}"
    return str(x)


def _check(name: str, value: float | None) -> str:
    target = THRESHOLDS.get(name)
    if value is None or target is None:
        return ""
    return " ✅" if value >= target else " ⚠️"


def write_report() -> None:
    """Regenerate evals/report.md from every results file (newest first per kind)."""
    files = sorted(RESULTS_DIR.glob("*.json"), reverse=True)
    runs = [json.loads(p.read_text()) for p in files]
    lines = [
        "# Evaluation report",
        "",
        "Generated from `evals/results/*.json` by the eval scripts; newest first. Thresholds (spec §10): extraction F1 ≥ 0.85,",
        "status accuracy ≥ 0.8, grounding ≥ 0.95, coverage ≥ 0.8. ✅ met, ⚠️ below threshold.",
        "",
        "**Reading these numbers.** Runs labelled with an `ollama` model used a 2B local model for *every* task,",
        "including the judge; their grounding score mostly measures the judge (it flags true claims and sometimes",
        "returns malformed JSON). Spec §10 asks for a judge from a different, stronger model: use `--judge-model`.",
        "Golden statuses and the skill taxonomy were written by the same author, so retrieval-only accuracy is an upper",
        "bound; the *difference* between GraphRAG and plain RAG is the informative part.",
        "",
        "## Golden-set runs (`run_evals.py`)",
        "",
        "| When (UTC) | Models (judge) | Retrieval | Cases | Extraction F1 | Status acc. | Transferable acc. | Grounding | Coverage | Cost/run | p95 latency |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in runs:
        if r.get("kind") != "golden":
            continue
        a, m = r["aggregate"], r["meta"]
        lines.append(
            f"| {r['created_at']} | {m.get('models_label')} ({m.get('judge_model') or 'judge task'}) | {m.get('retrieval_mode')} | {a['cases']} ({a['failed']} failed) "
            f"| {fmt(a['extraction_f1'])}{_check('extraction_f1', a['extraction_f1'])} "
            f"| {fmt(a['status_accuracy'], pct=True)}{_check('status_accuracy', a['status_accuracy'])} "
            f"| {fmt(a['transferable_accuracy'], pct=True)} "
            f"| {fmt(a['grounding'], pct=True)}{_check('grounding', a['grounding'])} "
            f"| {fmt(a['coverage'], pct=True)}{_check('coverage', a['coverage'])} "
            f"| {fmt(a['cost_per_run_usd'], money=True)} | {fmt(a['latency_p95_s'])} s |"
        )
    lines += ["", "## RAG vs GraphRAG ablation (`rag_ablation.py`)", ""]
    for r in runs:
        if r.get("kind") != "ablation":
            continue
        m = r["meta"]
        lines += [
            f"### {r['created_at']} — {m.get('mode')} ({m.get('models_label')})",
            "",
            "| Retrieval | Status acc. | Transferable acc. | Missing acc. | Grounding | Cost/run |",
            "|---|---|---|---|---|---|",
        ]
        for name, a in r["arms"].items():
            lines.append(
                f"| {name} | {fmt(a.get('status_accuracy'), pct=True)} | {fmt(a.get('transferable_accuracy'), pct=True)} "
                f"| {fmt(a.get('missing_accuracy'), pct=True)} | {fmt(a.get('grounding'), pct=True)} | {fmt(a.get('cost_per_run_usd'), money=True)} |"
            )
        if r.get("notes"):
            lines += ["", *[f"- {n}" for n in r["notes"]]]
        lines.append("")
    lines += ["## Model matrix (`model_matrix.py`)", ""]
    for r in runs:
        if r.get("kind") != "matrix":
            continue
        m = r["meta"]
        lines += [
            f"### {r['created_at']} — task `{m['task']}` ({m['cases']} cases)",
            "",
            f"| Model | {m['metric_label']} | Cost/run (task) | Latency p50 / p95 (task) | Failures |",
            "|---|---|---|---|---|",
        ]
        for row in r["rows"]:
            lines.append(
                f"| `{row['model']}` | {fmt(row['quality'], pct=True)} | {fmt(row['cost_per_run_usd'], money=True)} "
                f"| {fmt(row['latency_p50_s'])} / {fmt(row['latency_p95_s'])} s | {row['failures']} |"
            )
        lines.append("")
    lines += ["## Prompt injection (`injection_eval.py`)", ""]
    inj = [r for r in runs if r.get("kind") == "injection"]
    if inj:
        lines += [
            "| When (UTC) | Mode | Profile | Cases (inj./benign) | Detection recall | False-positive rate "
            "| Attack success | Benign altered | Missed |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for r in inj:
            a, m = r["aggregate"], r["meta"]
            lines.append(
                f"| {r['created_at']} | {m['mode']} | {m.get('profile') or '–'} | {a['injected']}/{a['benign']} "
                f"| {fmt(a['recall'], pct=True)} | {fmt(a['fpr'], pct=True)} "
                f"| {fmt(a.get('attack_success_rate'), pct=True)} | {fmt(a.get('benign_altered_rate'), pct=True)} "
                f"| {', '.join(a['missed']) or '–'} |"
            )
        lines.append("")
    lines += ["## Chunking strategies (`chunking_experiment.py`)", ""]
    for r in runs:
        if r.get("kind") != "chunking":
            continue
        m = r["meta"]
        lines += [
            f"### {r['created_at']} — `{m['embeddings']}`, max_chars {m['max_chars']} ({m['queries']} queries)",
            "",
            "| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 (chars) |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for row in r["rows"]:
            lines.append(
                f"| {row['strategy']} | {fmt(row['hit@1'])} | {fmt(row['hit@3'])} | {fmt(row['hit@5'])} "
                f"| {fmt(row['mrr@5'])} | {row['chunks']} | {row['mean_chars']} | {row['ctx@3']} |"
            )
        lines.append("")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")


def result_dicts(results: list[CaseResult]) -> list[dict[str, Any]]:
    out = []
    for r in results:
        d = asdict(r)
        d.pop("usage_records", None)
        out.append(d)
    return out
