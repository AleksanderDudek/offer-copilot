"""Triage (quick check, ADR 0012): after matching, pause with the match summary; the candidate decides whether to
write the application (``draft`` → writer, same run, nothing analysed again) or to skip the offer (``stop``)."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.graph.nodes.common import opt, traced
from app.graph.state import GraphContext, OfferState

TRIAGE_ACTIONS = ("draft", "stop")


def triage_payload(state: OfferState) -> dict[str, Any]:
    offer, match = state.get("offer"), state.get("match")
    missing = (
        [r.requirement for r in match.requirements if r.status == "missing" and not r.nice_to_have]
        if match
        else []
    )
    return {
        "type": "triage",
        "run_id": state.get("run_id"),
        "offer": {
            "title": offer.title,
            "company": offer.company,
            "url": offer.source_url,
            "work_mode": offer.work_mode,
            "salaries": [s.model_dump(mode="json") for s in offer.salaries],
        }
        if offer
        else None,
        "match": {
            "overall_score": match.overall_score,
            "counts": match.counts,
            "summary": match.summary,
            "strengths": match.strengths,
            "gaps": match.gaps,
            "missing_required": missing[:10],
        }
        if match
        else None,
        "actions": list(TRIAGE_ACTIONS),
    }


def normalize_triage(raw: Any) -> str:
    action = raw.get("action") if isinstance(raw, dict) else None
    return action if action in TRIAGE_ACTIONS else "stop"


@traced("triage")
async def triage(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    auto = opt(state, "auto_triage")  # evals and batch scripts: "draft" | "stop" without a pause
    raw = {"action": auto} if auto in TRIAGE_ACTIONS else interrupt(triage_payload(state))
    action = normalize_triage(raw)
    if action == "stop":
        return {"decision": "stop", "approved": False, "messages": [AIMessage("triage: skipped this offer")]}
    return {"decision": None, "messages": [AIMessage("triage: writing the application")]}


def route_after_matching(state: OfferState) -> str:
    """Quick runs pause for triage after matching; full runs go straight to the writer."""
    if state.get("error"):
        return END
    return "triage" if state.get("mode") == "quick" else "writer"


def route_after_triage(state: OfferState) -> str:
    return END if state.get("decision") == "stop" or state.get("error") else "writer"
