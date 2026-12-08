"""LangGraph wiring.

START → supervisor → offer_analyst → profile_matcher → [triage ⏸] → writer → reviewer
                                                               ↑___(fail, rounds < 2)___|
                                                        (pass / rounds = 2) → human_approval ⏸ → END
triage only in quick mode (``draft`` → writer, ``stop`` → END); human_approval → writer on "revise" (a human asked
for changes); any error → END.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from app.graph.nodes.approval import human_approval
from app.graph.nodes.offer_analyst import offer_analyst
from app.graph.nodes.profile_matcher import profile_matcher
from app.graph.nodes.reviewer import reviewer
from app.graph.nodes.supervisor import after, route_after_review, supervisor
from app.graph.nodes.triage import route_after_matching, route_after_triage, triage
from app.graph.nodes.writer import writer
from app.graph.state import GraphContext, OfferState

NODES: dict[str, Any] = {
    "supervisor": supervisor,
    "offer_analyst": offer_analyst,
    "profile_matcher": profile_matcher,
    "triage": triage,
    "writer": writer,
    "reviewer": reviewer,
    "human_approval": human_approval,
}


def route_after_approval(state: OfferState) -> str:
    if state.get("error"):
        return END
    decision = state.get("decision")
    if decision == "revise":
        return "writer"
    if decision == "pending":
        return "human_approval"
    return END


def build_graph(
    checkpointer: BaseCheckpointSaver[Any] | None = None, interrupt_before: list[str] | None = None
) -> Any:
    """``interrupt_before`` stops a run early (evals that only need extraction/matching skip writing costs)."""
    g: StateGraph[OfferState, GraphContext, OfferState, OfferState] = StateGraph(
        OfferState, context_schema=GraphContext
    )
    for name, node in NODES.items():
        g.add_node(name, node)

    g.add_edge(START, "supervisor")
    g.add_conditional_edges("supervisor", after("offer_analyst"), ["offer_analyst", END])
    g.add_conditional_edges("offer_analyst", after("profile_matcher"), ["profile_matcher", END])
    g.add_conditional_edges("profile_matcher", route_after_matching, ["triage", "writer", END])
    g.add_conditional_edges("triage", route_after_triage, ["writer", END])
    g.add_conditional_edges("writer", after("reviewer"), ["reviewer", END])
    g.add_conditional_edges("reviewer", route_after_review, ["writer", "human_approval", END])
    g.add_conditional_edges("human_approval", route_after_approval, ["writer", "human_approval", END])
    return g.compile(checkpointer=checkpointer, interrupt_before=interrupt_before, name="offer_copilot")
