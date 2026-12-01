"""Human approval: pause with interrupt(); resume with approve / reject / revise (+ optional edits)."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.graph.nodes.common import opt, traced
from app.graph.state import GraphContext, OfferState
from app.models.schemas import Draft


def normalize_decision(raw: Any) -> tuple[str, dict[str, str], str | None]:
    """Accepts the spec's ``{approved, edits?}`` and the richer ``{action, edits?, feedback?}``."""
    if not isinstance(raw, dict):
        raw = {"approved": bool(raw)}
    action = raw.get("action")
    if action not in ("approve", "reject", "revise"):
        action = "approve" if raw.get("approved") else "reject"
    edits = {
        k: v
        for k, v in (raw.get("edits") or {}).items()
        if k in ("cv_markdown", "recruiter_message") and isinstance(v, str)
    }
    feedback = raw.get("feedback")
    return action, edits, feedback if isinstance(feedback, str) and feedback.strip() else None


def approval_payload(state: OfferState, revisions_left: int) -> dict[str, Any]:
    draft, review, match, offer = (
        state.get("draft"),
        state.get("review"),
        state.get("match"),
        state.get("offer"),
    )
    return {
        "type": "approval",
        "run_id": state.get("run_id"),
        "offer": {"title": offer.title, "company": offer.company, "url": offer.source_url} if offer else None,
        "match": {"overall_score": match.overall_score, "counts": match.counts} if match else None,
        "draft": draft.model_dump(mode="json") if draft else None,
        "review": review.model_dump(mode="json") if review else None,
        "revisions_left": revisions_left,
    }


@traced("human_approval")
async def human_approval(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    used = state.get("human_revisions", 0)
    left = max(0, runtime.context.max_human_revisions - used)
    auto = opt(state, "auto_approve")
    raw = (
        {"action": "approve" if auto else "reject"}
        if auto is not None
        else interrupt(approval_payload(state, left))
    )
    action, edits, feedback = normalize_decision(raw)

    draft = state.get("draft")
    assert draft is not None
    if edits:
        draft = Draft(**{**draft.model_dump(exclude={"message_words"}), **edits})

    if action == "revise":
        if left <= 0:
            return {
                "decision": "pending",
                "draft": draft,
                "messages": [AIMessage("human_approval: revision limit reached")],
            }
        return {
            "decision": "revise",
            "draft": draft,
            "human_feedback": feedback or "Improve the draft.",
            "human_revisions": used + 1,
            "review_rounds": 0,
            "review": None,
            "messages": [AIMessage(f"human_approval: changes requested — {feedback or '(no comment)'}")],
        }
    if action == "reject":
        return {
            "decision": "reject",
            "approved": False,
            "draft": draft,
            "messages": [AIMessage("human_approval: rejected")],
        }

    offer, match = state.get("offer"), state.get("match")
    assert offer is not None
    saved = await runtime.context.tools.call(
        "tracker",
        "save_application",
        {
            "application": {
                "run_id": state.get("run_id"),
                "offer_url": offer.source_url,
                "title": offer.title,
                "company": offer.company,
                "match_score": match.overall_score if match else None,
                "cv_markdown": draft.cv_markdown,
                "recruiter_message": draft.recruiter_message,
                "offer": offer.model_dump(mode="json"),
                "status": "draft",
            }
        },
    )
    return {
        "decision": "approve",
        "approved": True,
        "draft": draft,
        "application_id": saved["id"],
        "messages": [AIMessage(f"human_approval: approved, saved application {saved['id']}")],
    }
