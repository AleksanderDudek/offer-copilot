"""Writer: tailored CV (markdown) + recruiter message from the match report and evidence only."""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from agentkit.context import fit_text, inline_untrusted, remaining, wrap_untrusted
from agentkit.llm import context_budget, get_text
from agentkit.prompts import load_prompt
from agentkit.tracing import emit, has_emitter
from app.graph.evidence import EvidenceRegistry
from app.graph.nodes.common import llm_args, traced
from app.graph.state import GraphContext, OfferState
from app.models.schemas import Draft, MatchReport, OfferSpec

_CV = re.compile(r"<cv>\s*(.*?)\s*</cv>", re.DOTALL | re.IGNORECASE)
_MSG = re.compile(r"<message>\s*(.*?)\s*(?:</message>|$)", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"^```(?:markdown|md)?\s*|\s*```$", re.IGNORECASE)
_FRONT = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.DOTALL)
LANG_NAME = {"pl": "Polish", "en": "English"}


def parse_draft(text: str) -> tuple[str, str]:
    cv_m, msg_m = _CV.search(text), _MSG.search(text)
    if cv_m:
        cv = cv_m.group(1)
    elif msg_m:
        cv = text[: msg_m.start()].replace("<cv>", "")
    else:
        cv = text
    message = msg_m.group(1) if msg_m else ""
    return _FENCE.sub("", cv.strip()).strip(), _FENCE.sub("", message.strip()).strip()


def match_block(match: MatchReport, reg: EvidenceRegistry) -> str:
    lines = [f"overall score: {match.overall_score}/100 — {match.summary}"]
    for r in match.requirements:
        labels = [lb for c in r.evidence_chunk_ids if (lb := reg.label(c))]
        kind = "nice-to-have" if r.nice_to_have else "required"
        path = f" | path: {r.graph_path.render()}" if r.graph_path and r.status == "transferable" else ""
        lines.append(
            f"- {inline_untrusted(r.requirement)} ({kind}): {r.status}, {r.score}/100 — {r.rationale} "
            f"[{', '.join(labels)}]{path}"
        )
    if match.strengths:
        lines.append("strengths: " + "; ".join(match.strengths))
    if match.gaps:
        lines.append("gaps: " + "; ".join(match.gaps))
    return "\n".join(lines)


def offer_brief(offer: OfferSpec) -> str:
    resp = "\n".join(f"- {r}" for r in offer.responsibilities[:8])
    return f"title: {offer.title}\ncompany: {offer.company or '-'}\nseniority: {offer.seniority or '-'}\nresponsibilities:\n{resp}"


async def load_base_cv(state: OfferState, runtime: Runtime[GraphContext]) -> str:
    if state.get("profile_cv"):
        return state["profile_cv"] or ""
    tools = runtime.context.tools
    docs = await tools.call("profile_kb", "list_documents")
    cv_doc = next((d for d in docs if d.get("doc_type") == "cv"), None)
    if cv_doc is None:
        return ""
    doc = await tools.call("profile_kb", "get_document", {"doc_id": cv_doc["id"]})
    return _FRONT.sub("", doc.get("content", "")).strip()


@traced("writer")
async def writer(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    offer, match = state.get("offer"), state.get("match")
    assert offer is not None and match is not None
    base_cv = await load_base_cv(state, runtime)
    reg = EvidenceRegistry(state.get("evidence", []))
    cited = [c for r in match.requirements for c in r.evidence_chunk_ids]
    previous, review = state.get("draft"), state.get("review")
    revision = previous.revision + 1 if previous else 0

    budget = context_budget("writing", **llm_args(state))
    cv_for_prompt = fit_text(base_cv, budget // 3) if budget else base_cv
    parts = [
        wrap_untrusted(offer_brief(offer), "untrusted_offer"),  # derived from the offer: still its data
        f"<match_report>\n{match_block(match, reg)}\n</match_report>",
        f"<base_cv>\n{cv_for_prompt}\n</base_cv>",
    ]
    if previous is not None:
        parts.append(
            f"<previous_draft>\n<cv>\n{previous.cv_markdown}\n</cv>\n<message>\n{previous.recruiter_message}\n</message>\n</previous_draft>"
        )
    if review is not None and not review.passed:
        issues = "\n".join(
            f"- [{i.severity}/{i.category}] {i.message}" + (f' ("{i.quote}")' if i.quote else "")
            for i in review.issues
        )
        parts.append(f"<review_issues>\n{issues}\n</review_issues>")
    if state.get("human_feedback"):
        parts.append(f"<human_feedback>\n{state.get('human_feedback')}\n</human_feedback>")
    parts.append(f"Write the CV and the message in {LANG_NAME[offer.language]}.")
    # Evidence fills what the fixed parts leave of the budget; what the match report cites is kept first.
    evidence = reg.render(
        max_chars=1200,
        limit=30,
        budget_tokens=remaining(budget, load_prompt("writing"), *parts),
        prefer=cited,
    )
    parts.insert(3, f"<evidence>\n{evidence}\n</evidence>")

    def live(text: str, attempt: int) -> None:  # the draft as it is written (ephemeral: never stored)
        emit("draft_delta", {"revision": revision, "attempt": attempt, "text": text})

    res = await get_text("writing", **llm_args(state)).ainvoke(
        lambda provider: [
            SystemMessage(content=load_prompt("writing", provider)),
            HumanMessage(content="\n\n".join(parts)),
        ],
        on_delta=live if has_emitter() else None,
    )
    cv, message = parse_draft(res.value)
    draft = Draft(cv_markdown=cv, recruiter_message=message, language=offer.language, revision=revision)
    note = f"writer: draft v{revision} ({len(cv.split())} words CV, {draft.message_words}-word message)"
    return {"draft": draft, "profile_cv": base_cv, "usage": res.usage, "messages": [AIMessage(note)]}
