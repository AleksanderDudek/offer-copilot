"""Offer analyst: fetch/parse the offer through mcp-offers, extract an OfferSpec, canonicalise skills."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from agentkit.context.isolation import wrap_untrusted
from agentkit.llm import get_structured
from agentkit.prompts import load_prompt
from app.graph.nodes.common import UserFacingError, llm_args, traced
from app.graph.state import GraphContext, OfferState
from app.mcp_client import ToolCallError
from app.models.schemas import OfferSpec, Requirement

MAX_OFFER_CHARS = 40_000


def offer_block(text: str, source: str | None) -> str:
    # The offer is untrusted: always wrapped (closing tags inside it neutralised), never mixed with instructions.
    return wrap_untrusted(text, "untrusted_offer", max_chars=MAX_OFFER_CHARS, source=source or "")


@traced("offer_analyst")
async def offer_analyst(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    tools = runtime.context.tools
    url = state.get("offer_url")
    hints = ""
    if state.get("input_kind") == "url" and url:
        try:
            fetched = await tools.call("offers", "fetch_offer", {"url": url})
            parsed = await tools.call(
                "offers", "parse_offer", {"html": fetched["html"], "url": fetched["final_url"]}
            )
        except ToolCallError as exc:
            raise UserFacingError(
                f"Could not read the offer page: {exc.message}. Paste the offer text instead."
            ) from exc
        text = parsed["text"]
        if parsed.get("skills"):
            hints = "\n\nSkills listed by the job board: " + ", ".join(parsed["skills"])
    else:
        text = state.get("input", "")
    if len(text.strip()) < 40:
        raise UserFacingError("Could not read any offer text from that page. Paste the offer text instead.")

    res = await get_structured("offer_extraction", OfferSpec, **llm_args(state)).ainvoke(
        lambda provider: [
            SystemMessage(content=load_prompt("offer_extraction", provider)),
            HumanMessage(content=offer_block(text + hints, url)),
        ]
    )
    offer = res.value
    offer.source_url = url  # system-owned field: never trust the model with it
    offer.salaries = [x for x in offer.salaries if (x.min or 0) > 0 or (x.max or 0) > 0]

    names = [r.name for r in [*offer.required_skills, *offer.nice_to_have]]
    if names:
        canon = await tools.call("profile_kb", "canonicalize", {"names": names})
        by_name = {c["name"]: c for c in canon}

        def apply(reqs: list[Requirement]) -> list[Requirement]:
            for r in reqs:
                c = by_name.get(r.name)
                r.canonical = c["canonical"] if c else None
            return reqs

        offer.required_skills = apply(offer.required_skills)
        offer.nice_to_have = apply(offer.nice_to_have)

    note = f"offer_analyst: {offer.title} @ {offer.company or '?'} — {len(offer.required_skills)} required, {len(offer.nice_to_have)} nice-to-have"
    return {
        "offer": offer,
        "offer_text": text[:MAX_OFFER_CHARS],
        "usage": res.usage,
        "messages": [AIMessage(note)],
    }
