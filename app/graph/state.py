"""Graph state and run-scoped context."""

from __future__ import annotations

import operator
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langgraph.graph.message import add_messages

from app.mcp_client import ToolGateway
from app.models.schemas import Draft, Evidence, GuardrailEvent, MatchReport, OfferSpec, Review, UsageRecord


class OfferState(TypedDict, total=False):
    run_id: str
    input: str  # URL or raw offer text
    file_ref: str | None  # an uploaded offer file (POST /uploads); read by mcp-offers, never by the graph
    model_overrides: dict[str, str]  # task -> "provider:model" for this run
    model_profile: str | None
    options: dict[
        str, Any
    ]  # retrieval_mode: graph|hybrid, auto_approve: bool|None, auto_triage, research: bool
    mode: Literal["full", "quick"]  # quick: pause for triage after matching (ADR 0012)

    input_kind: Literal["url", "text", "file"]
    offer_url: str | None
    offer_text: str | None
    offer: OfferSpec | None
    evidence: list[Evidence]
    profile_cv: str | None  # base CV text (from profile-kb), the writer's and reviewer's second fact source
    match: MatchReport | None
    draft: Draft | None
    review: Review | None
    review_rounds: int
    human_feedback: str | None
    human_revisions: int
    decision: Literal["approve", "reject", "revise", "pending", "stop"] | None
    approved: bool | None
    application_id: str | None
    error: str | None

    usage: Annotated[list[UsageRecord], operator.add]  # tokens and cost per call (task, provider, model)
    guardrail_events: Annotated[list[GuardrailEvent], operator.add]  # every guardrail that fired (spec §12)
    messages: Annotated[list[Any], add_messages]  # human-readable trail of what each agent decided


@dataclass
class GraphContext:
    """Run-scoped dependencies injected by LangGraph (``Runtime.context``)."""

    tools: ToolGateway
    max_tool_steps: int = 2
    max_human_revisions: int = 3
    max_requirements: int = 25
    matching_batch_size: int = 12  # ADR 0013: longer offers are assessed in parallel batches
