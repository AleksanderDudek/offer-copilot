"""Offer analyst: fetch/parse the offer (URL, uploaded file or pasted text) through mcp-offers, extract an
OfferSpec, canonicalise skills.

Extraction is a Pydantic AI agent (ADR 0011) run on the ``offer_extraction`` models through
``agentkit.llm.agents.TaskAgent``: same router, fallbacks and cost accounting as the LangGraph nodes. Its output
validator checks the extraction against the offer text and asks the model to correct itself (``ModelRetry``);
on the last attempt it keeps only what the offer supports.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.runtime import Runtime
from pydantic_ai import ModelRetry, RunContext

from agentkit.context.isolation import wrap_untrusted
from agentkit.llm.agents import TaskAgent
from agentkit.prompts import load_prompt
from app.graph.nodes.common import UserFacingError, llm_args, traced
from app.graph.state import GraphContext, OfferState
from app.guardrails import get_guardrails_config, screen_offer
from app.mcp_client import ToolCallError
from app.models.schemas import GuardrailEvent, OfferSpec, Requirement

MAX_OFFER_CHARS = 40_000


def offer_block(text: str, source: str | None) -> str:
    # The offer is untrusted: always wrapped (closing tags inside it neutralised), never mixed with instructions.
    return wrap_untrusted(text, "untrusted_offer", max_chars=MAX_OFFER_CHARS, source=source or "")


_NON_KEY = re.compile(r"[^0-9a-ząćęłńóśźż+#]+")
_ALIASES = re.compile(r"[/(),;]| or | lub ")


def _key(text: str) -> str:
    return _NON_KEY.sub("", text.casefold())


MAX_SKILL_NAME = 80  # longer than any skill name; a "name" that runs on is text steering the next prompts


def skill_name_ok(name: str) -> bool:
    """A requirement name the later prompts can carry: printable text on one line with single spaces, no markup,
    at most ``MAX_SKILL_NAME`` characters (``\r``, a vertical tab or a Unicode line separator would start a line)."""
    return (
        0 < len(name) <= MAX_SKILL_NAME
        and name.isprintable()
        and name == " ".join(name.split())
        and not re.search(r"[<>]", name)
    )


def appears_in(name: str, text_key: str) -> bool:
    """Whether a skill name (or one of its spelled-out aliases, "Kubernetes (K8s)") occurs in the offer text.

    Compared without spaces and punctuation, so "Node.js" matches "NodeJS" and "CI/CD" matches "CI / CD"."""
    parts = [p for p in (_key(x) for x in [name, *_ALIASES.split(name)]) if p]
    return any(p in text_key for p in parts)


@dataclass
class OfferSource:
    """Agent dependencies: the text the model was shown, normalised once for the grounding check."""

    text: str

    def __post_init__(self) -> None:
        self.key = _key(self.text)


offer_agent: TaskAgent[OfferSource, OfferSpec] = TaskAgent(
    "offer_extraction", OfferSpec, deps_type=OfferSource, name="offer_analyst", output_retries=1
)


@offer_agent.output_validator
def grounded_offer(ctx: RunContext[OfferSource], offer: OfferSpec) -> OfferSpec:
    """Requirements must come from the offer. First time: ask for a correction. Last attempt: drop them."""
    reqs = [*offer.required_skills, *offer.nice_to_have]
    malformed = [r.name for r in reqs if not skill_name_ok(r.name)]
    ungrounded = [r.name for r in reqs if r.name not in malformed and not appears_in(r.name, ctx.deps.key)]
    problems = []
    if ungrounded:
        problems.append(
            "These skills do not appear in the offer text: "
            + ", ".join(ungrounded)
            + ". List only skills the offer names, in the offer's own words."
        )
    if malformed:
        problems.append(
            f"{len(malformed)} skill name(s) are not short skill names: give each skill as a short name "
            f"(one line, at most {MAX_SKILL_NAME} characters, no markup)."
        )
    ungrounded += malformed
    if not offer.title.strip():
        problems.append("The title is empty: use the job title stated in the offer.")
    if problems and ctx.retry < ctx.max_retries:
        raise ModelRetry(" ".join(problems))
    if ungrounded:
        drop = set(ungrounded)
        offer.required_skills = [r for r in offer.required_skills if r.name not in drop]
        offer.nice_to_have = [r for r in offer.nice_to_have if r.name not in drop]
    for sal in offer.salaries:
        if sal.min is not None and sal.max is not None and sal.min > sal.max:
            sal.min, sal.max = sal.max, sal.min
    return offer


@traced("offer_analyst")
async def offer_analyst(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    tools = runtime.context.tools
    url = state.get("offer_url")
    hints = ""
    kind = state.get("input_kind")
    if kind in ("url", "file"):
        try:
            if kind == "file":
                parsed = await tools.call("offers", "parse_document", {"file_ref": state.get("file_ref")})
            else:
                fetched = await tools.call("offers", "fetch_offer", {"url": url})
                parsed = await tools.call(
                    "offers", "parse_document", {"html": fetched["html"], "url": fetched["final_url"]}
                )
        except ToolCallError as exc:
            what = "the uploaded file" if kind == "file" else "the offer page"
            raise UserFacingError(
                f"Could not read {what}: {exc.message}. Paste the offer text instead."
            ) from exc
        text = parsed["text"]
        if parsed.get("skills"):  # page JSON-LD: as untrusted as the rest, so screened together with it below
            hints = "\n\nSkills listed by the job board: " + ", ".join(parsed["skills"])
    else:
        text = state.get("input", "")
    if len(text.strip()) < 40:
        where = "that file" if kind == "file" else "that page"
        raise UserFacingError(f"Could not read any offer text from {where}. Paste the offer text instead.")
    text += hints

    # Guardrails (spec §12): size limit, invisible characters, prompt-injection screening.
    cfg = get_guardrails_config()
    events: list[GuardrailEvent] = []
    limit = cfg.input.max_offer_chars
    if len(text) > limit:
        events.append(
            GuardrailEvent(
                kind="input_size",
                action="truncated",
                node="offer_analyst",
                detail=f"The offer was cut to {limit} characters ({len(text)} given).",
            )
        )
        text = text[:limit]
    screening = await screen_offer(text, cfg.injection, node="offer_analyst", llm_args=llm_args(state))
    events += screening.events
    if screening.action == "blocked":
        raise UserFacingError(
            "The offer contains instructions aimed at AI systems, so it was not analysed. "
            "Paste the offer without them, or ask the operator to relax the injection policy.",
            events=events,
            usage=screening.usage,
        )
    text = screening.text

    res = await offer_agent.run(
        offer_block(text, url),
        deps=OfferSource(text),
        instructions=lambda provider: load_prompt("offer_extraction", provider),
        **llm_args(state),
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
        "offer_text": text,
        "usage": [*screening.usage, *res.usage],
        "guardrail_events": events,
        "messages": [AIMessage(note)],
    }
