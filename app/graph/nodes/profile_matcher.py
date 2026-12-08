"""Profile matcher: per-requirement retrieval through mcp-profile-kb, an optional bounded research loop
(tool calling) for requirements without evidence, then a structured assessment — one call, or for long offers
parallel calls over batches of ``matching_batch_size`` requirements merged into one report (ADR 0013).

Guardrail: a requirement marked direct/transferable must cite evidence. If the model forgot, retrieval
evidence that agrees with the status is attached; otherwise the requirement is downgraded to missing.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.runtime import Runtime

from agentkit.context import inline_untrusted, remaining, wrap_untrusted
from agentkit.llm import context_budget, get_structured, get_tool_caller
from agentkit.prompts import load_prompt
from app.graph.evidence import EvidenceRegistry
from app.graph.nodes.common import llm_args, opt, traced
from app.graph.state import GraphContext, OfferState
from app.mcp_client import ToolCallError
from app.models.schemas import (
    GraphPath,
    GuardrailEvent,
    MatchAssessment,
    MatchReport,
    OfferSpec,
    Requirement,
    RequirementAssessment,
    RequirementMatch,
    UsageRecord,
    compute_overall_score,
)
from kg.resolve import squash
from kg.taxonomy import norm

FALLBACK_SCORE = {"direct": 65, "transferable": 40, "missing": 0}


async def _retrieve(tools: Any, req: Requirement, mode: str) -> dict[str, Any]:
    if mode == "graph":
        r = await tools.call("profile_kb", "graph_search", {"skill": req.key, "hops": 2, "k": 4})
        return {
            "match_type": r["match_type"],
            "explanation": r.get("explanation", ""),
            "paths": r.get("paths", []),
            "hits": r.get("hits", []),
        }
    query = (
        req.name
        if not req.canonical or norm(req.canonical) == norm(req.name)
        else f"{req.name} {req.canonical}"
    )
    r = await tools.call("profile_kb", "search", {"query": query, "k": 4})
    return {"match_type": None, "explanation": "", "paths": [], "hits": r.get("hits", [])}


def _requirements_block(
    reqs: list[tuple[Requirement, bool]], results: list[dict[str, Any]], reg: EvidenceRegistry
) -> str:
    lines = []
    for i, ((req, nice), res) in enumerate(zip(reqs, results, strict=True), start=1):
        kind = "nice-to-have" if nice else "required"
        level = f", level: {req.level}" if req.level != "unspecified" else ""
        canon = (
            f" (canonical: {req.canonical})"
            if req.canonical and norm(req.canonical) != norm(req.name)
            else ""
        )
        head = f"{i}. {inline_untrusted(req.name)}{canon} — {kind}{level}"  # the name is the offer's text
        mt = f"graph match: {res['match_type']}" if res["match_type"] else "retrieval: text search only"
        labels = [lb for h in res["hits"] if (lb := reg.label(h["chunk_id"]))]
        paths = "; ".join(p.get("rendered") or GraphPath(**p).render() for p in res["paths"][:3])
        # the explanation and the paths repeat the requirement's name: escaped like it
        why = f" — {inline_untrusted(res['explanation'], 300)}" if res["explanation"] else ""
        parts = [head, f"   {mt}{why}"]
        if paths:
            parts.append(f"   paths: {inline_untrusted(paths, 600)}")
        parts.append(f"   evidence: {', '.join(labels) if labels else 'none found'}")
        lines.append("\n".join(parts))
    return "\n".join(lines)


def _offer_header(offer: OfferSpec) -> str:
    # Fields extracted from the offer are still the offer's (untrusted) text: wrapped and escaped like it.
    brief = (
        f"title: {offer.title}\ncompany: {offer.company or '-'}\nseniority: {offer.seniority or '-'}\n"
        f"work_mode: {offer.work_mode}\nlanguage: {offer.language}"
    )
    return wrap_untrusted(brief, "untrusted_offer")


MAX_CALLS_PER_STEP = 3
_TOOL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def _tool_error(exc: ToolCallError) -> str:
    """What the model is told when a tool fails: the server's answer (a refused argument, a missing path; crashes are
    masked by the server, mcp_servers/common.py), but not a transport error, which may name hosts."""
    msg = exc.message
    if msg.startswith(("transport error", "reconnect failed", "unknown MCP server")):
        return "error: the tool is unavailable; continue without it"
    return f"error: {msg[:300]}"


async def _research(
    state: OfferState, runtime: Runtime[GraphContext], reg: EvidenceRegistry, context: str, weak: list[str]
) -> tuple[list[UsageRecord], list[BaseMessage], set[str], list[GuardrailEvent]]:
    """Let the model search for the weak requirements. Returns usage, trail, every chunk id it was shown (new or
    already retrieved for another requirement: a batch must see what research found for it) and guardrail events.

    Every tool call the model makes gets an answer (a provider refuses a turn with an unanswered call): at most
    ``MAX_CALLS_PER_STEP`` run per step, the rest are told to wait; a tool this step did not offer is refused."""
    tools = runtime.context.tools
    lc_tools = await tools.langchain_tools("profile_kb", ["search", "explain_path"])
    offered = {t.name for t in lc_tools}  # what the model was actually given, not what was asked for
    usage: list[UsageRecord] = []
    convo: list[BaseMessage] = [
        HumanMessage(content=f"{context}\n\nRequirements without evidence so far: {', '.join(weak)}")
    ]
    trail: list[BaseMessage] = []
    surfaced: set[str] = set()
    refused: list[str] = []
    if not lc_tools:
        return usage, trail, surfaced, []
    caller = get_tool_caller("matching", lc_tools, **llm_args(state))
    for _ in range(runtime.context.max_tool_steps):
        res = await caller.ainvoke(
            lambda p: [SystemMessage(content=load_prompt("matching_research", p)), *convo]
        )
        usage += res.usage
        ai = res.value
        if not ai.tool_calls:
            break
        convo.append(ai)
        for i, call in enumerate(ai.tool_calls):
            if i >= MAX_CALLS_PER_STEP:
                convo.append(
                    ToolMessage(
                        content=f"error: at most {MAX_CALLS_PER_STEP} tool calls per step; ask again next step",
                        tool_call_id=call["id"],
                    )
                )
                continue
            if (
                call["name"] not in offered
            ):  # least privilege: only what this step offered, never another tool
                refused.append(call["name"] if _TOOL_NAME.match(call["name"]) else "(not a tool name)")
                convo.append(
                    ToolMessage(
                        content=f"error: {call['name'][:64]!r} is not offered here; use one of {sorted(offered)}",
                        tool_call_id=call["id"],
                    )
                )
                continue
            try:
                out = await tools.call("profile_kb", call["name"], dict(call["args"]))
                found = out.get("hits", []) if isinstance(out, dict) else []
                labels = [reg.add_hit(h, requirement=None) for h in found]
                surfaced.update(h["chunk_id"] for h in found)
                for cid in out.get("evidence_chunk_ids", []) if isinstance(out, dict) else []:
                    if (lb := reg.label(cid)) and lb not in labels:
                        labels.append(lb)
                        surfaced.add(cid)
                text = json.dumps(
                    {"rendered": out.get("rendered")}
                    if call["name"] == "explain_path"
                    else {
                        "results": [
                            {
                                "label": reg.label(h["chunk_id"]),
                                "where": h.get("heading"),
                                "text": h["text"][:500],
                            }
                            for h in found
                        ]
                    },
                    ensure_ascii=False,
                )
            except ToolCallError as exc:
                text = _tool_error(exc)
            convo.append(ToolMessage(content=text, tool_call_id=call["id"]))
            trail.append(
                AIMessage(
                    f"profile_matcher: research {call['name']}({json.dumps(call['args'], ensure_ascii=False)})"
                )
            )
    events = (
        [
            GuardrailEvent(
                kind="injection",
                action="blocked",
                node="profile_matcher",
                detail=f"the model asked for tools this step does not offer: {', '.join(sorted(set(refused)))}"[
                    :300
                ],
                count=len(refused),
                rules=["tool_not_offered"],
            )
        ]
        if refused
        else []
    )
    return usage, trail, surfaced, events


def build_report(
    offer_reqs: list[tuple[Requirement, bool]],
    results: list[dict[str, Any]],
    assessment: MatchAssessment,
    reg: EvidenceRegistry,
    mode: str,
    only: set[str] | None = None,
) -> MatchReport:
    by_name: dict[str, RequirementAssessment] = {}
    for a in assessment.requirements:
        for key in (
            norm(a.requirement),
            squash(a.requirement),
            squash(re.sub(r"^\d+\.\s*", "", a.requirement)),
        ):
            by_name.setdefault(key, a)
    # Same count and no name matches at all: the model renamed items but kept the order.
    positional = len(assessment.requirements) == len(offer_reqs)
    matches: list[RequirementMatch] = []
    for i, ((req, nice), res) in enumerate(zip(offer_reqs, results, strict=True)):
        found = next(
            (
                by_name[k]
                for k in (norm(req.name), norm(req.key), squash(req.name), squash(req.key))
                if k in by_name
            ),
            None,
        )
        if (
            found is None
            and positional
            and not any(
                squash(x.requirement) == squash(r.name)
                for x in assessment.requirements
                for r, _ in offer_reqs
            )
        ):
            found = assessment.requirements[i]
        retrieved = [h["chunk_id"] for h in res["hits"]]
        if found is not None:
            a = found
        else:
            status = {"direct": "direct", "transferable": "transferable"}.get(
                res["match_type"] or "", "missing"
            )
            a = RequirementAssessment(
                requirement=req.name,
                status=status,
                score=FALLBACK_SCORE[status],
                rationale=res["explanation"] or "Not assessed by the model; status taken from retrieval.",
                evidence_chunk_ids=[],
            )
        ids = reg.resolve(a.evidence_chunk_ids, only)
        status, score, rationale = a.status, a.score, a.rationale
        if status != "missing" and not ids:
            agrees = res["match_type"] in (status, None) and retrieved
            if agrees:
                ids = retrieved[:2]
            else:
                status, score = "missing", min(score, 10)
                rationale = f"{rationale} (downgraded: no supporting evidence was cited)"
        path = (
            next(
                (
                    GraphPath(
                        nodes=p["nodes"],
                        relations=p["relations"],
                        evidence_chunk_ids=p.get("evidence_chunk_ids", []),
                    )
                    for p in res["paths"]
                ),
                None,
            )
            if status != "missing"
            else None
        )
        matches.append(
            RequirementMatch(
                requirement=req.name,
                canonical=req.canonical,
                level=req.level,
                nice_to_have=nice,
                status=status,
                score=score,
                rationale=rationale,
                evidence_chunk_ids=ids,
                graph_path=path,
            )
        )
    return MatchReport(
        overall_score=compute_overall_score(matches),
        summary=assessment.summary,
        requirements=matches,
        strengths=assessment.strengths[:5],
        gaps=assessment.gaps[:5],
        retrieval_mode="graph" if mode == "graph" else "hybrid",
    )


def split_batches(n: int, size: int) -> list[range]:
    """Consecutive index ranges of at most ``size`` (``0`` = one batch); a lone last item joins the batch before."""
    if size <= 0 or n <= size:
        return [range(n)]
    batches = [range(start, min(start + size, n)) for start in range(0, n, size)]
    if len(batches[-1]) == 1:
        last, prev = batches.pop(), batches.pop()
        batches.append(range(prev.start, last.stop))
    return batches


def _round_robin(lists: list[list[str]], limit: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for i in range(max((len(x) for x in lists), default=0)):
        for items in lists:
            if i < len(items) and norm(items[i]) not in seen and len(out) < limit:
                seen.add(norm(items[i]))
                out.append(items[i])
    return out


def merge_reports(parts: list[MatchReport]) -> MatchReport:
    """One report from batch reports: requirements in offer order, the overall score over all of them, batch
    summaries joined, strengths and gaps taken in turn from each batch (no duplicates, five at most)."""
    if len(parts) == 1:
        return parts[0]
    requirements = [r for p in parts for r in p.requirements]
    summaries = dict.fromkeys(p.summary.strip() for p in parts if p.summary.strip())
    return MatchReport(
        overall_score=compute_overall_score(requirements),
        summary=" ".join(summaries),
        requirements=requirements,
        strengths=_round_robin([p.strengths for p in parts], 5),
        gaps=_round_robin([p.gaps for p in parts], 5),
        retrieval_mode=parts[0].retrieval_mode,
    )


async def _assess(
    state: OfferState,
    offer: OfferSpec,
    reqs: list[tuple[Requirement, bool]],
    results: list[dict[str, Any]],
    reg: EvidenceRegistry,
    mode: str,
    only: set[str] | None,
) -> tuple[MatchReport, list[UsageRecord]]:
    """One structured assessment of ``reqs`` with the evidence in ``only`` (all evidence when ``None``)."""
    context = (
        f"{_offer_header(offer)}\n<requirements>\n{_requirements_block(reqs, results, reg)}\n</requirements>"
    )
    budget = remaining(context_budget("matching", **llm_args(state)), load_prompt("matching"), context)
    evidence = reg.render(budget_tokens=budget, only=only)
    assessed = await get_structured("matching", MatchAssessment, **llm_args(state)).ainvoke(
        lambda provider: [
            SystemMessage(content=load_prompt("matching", provider)),
            HumanMessage(content=f"{context}\n\n<evidence>\n{evidence}\n</evidence>"),
        ]
    )
    return build_report(reqs, results, assessed.value, reg, mode, only), assessed.usage


@traced("profile_matcher")
async def profile_matcher(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    offer = state.get("offer")
    assert offer is not None
    tools = runtime.context.tools
    mode = opt(state, "retrieval_mode", "graph")
    reqs = offer.all_requirements()[: runtime.context.max_requirements]
    sem = asyncio.Semaphore(5)

    async def one(req: Requirement) -> dict[str, Any]:
        async with sem:
            return await _retrieve(tools, req, mode)

    results = list(await asyncio.gather(*(one(r) for r, _ in reqs)))
    reg = EvidenceRegistry()
    for (req, _nice), res in zip(reqs, results, strict=True):
        for hit in res["hits"]:
            reg.add_hit(hit, requirement=req.key, match_type=res["match_type"], paths=res["paths"])

    usage: list[UsageRecord] = []
    trail: list[BaseMessage] = []
    researched: set[str] = set()  # what research showed for the weak ones: every batch sees it
    events: list[GuardrailEvent] = []
    weak = [
        inline_untrusted(req.name) for (req, _), res in zip(reqs, results, strict=True) if not res["hits"]
    ]
    if weak and opt(state, "research", True) and runtime.context.max_tool_steps > 0:
        context = f"{_offer_header(offer)}\n<requirements>\n{_requirements_block(reqs, results, reg)}\n</requirements>"
        r_usage, trail, researched, events = await _research(state, runtime, reg, context, weak)
        usage += r_usage

    batches = split_batches(len(reqs), runtime.context.matching_batch_size)
    if len(batches) == 1:
        parts = [await _assess(state, offer, reqs, results, reg, mode, None)]
    else:
        # A TaskGroup: when one batch fails (all models down, budget spent), the others are cancelled instead of
        # spending on a run that has already failed.
        try:
            async with asyncio.TaskGroup() as tg:
                tasks = [
                    tg.create_task(
                        _assess(
                            state,
                            offer,
                            [reqs[i] for i in b],
                            [results[i] for i in b],
                            reg,
                            mode,
                            {h["chunk_id"] for i in b for h in results[i]["hits"]} | researched,
                        )
                    )
                    for b in batches
                ]
        except ExceptionGroup as group:  # callers expect the error itself (BudgetExceededError, ...)
            raise group.exceptions[0] from None
        parts = [t.result() for t in tasks]
    for _, part_usage in parts:
        usage += part_usage
    report = merge_reports([r for r, _ in parts])
    split = f" ({len(batches)} batches in parallel)" if len(batches) > 1 else ""
    note = f"profile_matcher: score {report.overall_score}/100 — {report.counts}{split}"
    return {
        "evidence": reg.items(),
        "match": report,
        "usage": usage,
        "messages": [*trail, AIMessage(note)],
        "guardrail_events": events,
    }
