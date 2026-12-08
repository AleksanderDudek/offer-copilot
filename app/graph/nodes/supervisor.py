"""Supervisor: intake classification and the routing policy of the whole graph.

Routing is deterministic wherever the state decides it (conditional edges below). The LLM (task
``supervisor``) is consulted only for an ambiguous input: short text with no URL that may or may not be a
job offer.
"""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.graph import END
from langgraph.runtime import Runtime

from agentkit.context import wrap_untrusted
from agentkit.llm import get_structured
from agentkit.prompts import load_prompt
from app.graph.nodes.common import UserFacingError, llm_args, traced
from app.graph.state import GraphContext, OfferState
from app.models.schemas import SupervisorDecision

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
OFFER_HINTS = re.compile(
    r"\b(requirements?|responsibilit|must[- ]have|nice[- ]to[- ]have|we offer|salary|b2b|uop|remote|hybrid|"
    r"experience with|years of experience|tech stack|wymagania|obowiązki|oferujemy|wynagrodzenie|mile widziane|"
    r"doświadczenie|zdaln|stawk|umowa|rekrutac|job|role|position|stanowisk)",
    re.IGNORECASE,
)
MIN_TEXT = 40


def classify_input(text: str) -> tuple[str, str | None]:
    """('url', url) | ('text', None) | ('ambiguous', None) | ('too_short', None)."""
    stripped = text.strip()
    urls = URL_RE.findall(stripped)
    if len(urls) == 1 and len(stripped) < 300:
        return "url", urls[0].rstrip(".,);")
    if len(stripped) < MIN_TEXT:
        return "too_short", None
    hints = len(set(m.group(0).lower() for m in OFFER_HINTS.finditer(stripped)))
    if len(stripped) >= 600 or hints >= 2:
        return "text", None
    return "ambiguous", None


@traced("supervisor")
async def supervisor(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    if state.get("file_ref"):
        return {"input_kind": "file", "messages": [AIMessage("supervisor: uploaded offer file → analyse")]}
    kind, url = classify_input(state.get("input", ""))
    if kind == "url":
        return {
            "input_kind": "url",
            "offer_url": url,
            "messages": [AIMessage(f"supervisor: URL input → fetch {url}")],
        }
    if kind == "text":
        return {"input_kind": "text", "messages": [AIMessage("supervisor: offer text → analyse")]}
    if kind == "too_short":
        raise UserFacingError("The input is too short. Paste the full job offer text or a link to it.")

    res = await get_structured("supervisor", SupervisorDecision, **llm_args(state)).ainvoke(
        lambda provider: [
            SystemMessage(content=load_prompt("supervisor", provider)),
            # possibly a fragment of an offer: the same untrusted block as offer text (screened later by the analyst)
            HumanMessage(content=wrap_untrusted(state.get("input", ""), "untrusted_offer", max_chars=4000)),
        ]
    )
    decision = res.value
    if decision.next == "reject":
        return {
            # the model's reason is shaped by the input itself: logged, not shown to the user
            "error": "This does not look like a job offer. Paste the full offer text or a link to it.",
            "usage": res.usage,
            "messages": [AIMessage(f"supervisor: rejected input ({decision.reason[:200]})")],
        }
    return {
        "input_kind": "text",
        "usage": res.usage,
        "messages": [AIMessage(f"supervisor: ambiguous input accepted ({decision.reason})")],
    }


# ---- routing policy (conditional edges) ----------------------------------------------------------


def after(next_node: str) -> Any:
    def route(state: OfferState) -> str:
        return END if state.get("error") else next_node

    route.__name__ = f"route_to_{next_node}"
    return route


MAX_REVIEW_ROUNDS = 2


def route_after_review(state: OfferState) -> str:
    if state.get("error"):
        return END
    review = state.get("review")
    if review is not None and not review.passed and state.get("review_rounds", 0) < MAX_REVIEW_ROUNDS:
        return "writer"
    return "human_approval"
