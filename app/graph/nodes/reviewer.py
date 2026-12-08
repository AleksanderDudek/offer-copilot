"""Reviewer: deterministic checks (length, language, coverage, over-claiming) + LLM grounding review."""

from __future__ import annotations

import re
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.runtime import Runtime

from agentkit.context import escape_tags, remaining
from agentkit.llm import context_budget, get_structured
from agentkit.prompts import load_prompt
from app.graph.evidence import EvidenceRegistry
from app.graph.nodes.common import llm_args, traced
from app.graph.nodes.writer import LANG_NAME, match_block
from app.graph.state import GraphContext, OfferState
from app.guardrails import foreign_contacts, get_guardrails_config, mask
from app.models.schemas import (
    Draft,
    GuardrailEvent,
    MatchReport,
    Review,
    ReviewAssessment,
    ReviewIssue,
)

MAX_MESSAGE_WORDS = 120
_PL_CHARS = set("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")
_PL_WORDS = {
    "i",
    "w",
    "z",
    "na",
    "do",
    "że",
    "się",
    "jest",
    "oraz",
    "dla",
    "przez",
    "jako",
    "nad",
    "doświadczenie",
    "projekt",
    "umiejętności",
    "zespół",
}
_EN_WORDS = {
    "the",
    "and",
    "of",
    "to",
    "in",
    "with",
    "for",
    "as",
    "on",
    "experience",
    "skills",
    "project",
    "team",
    "built",
}


def detect_language(text: str) -> str | None:
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 80:
        return None
    words = re.findall(r"[a-ząćęłńóśźż]+", text.lower())
    pl = (
        sum(w in _PL_WORDS for w in words)
        + 3 * sum(c in _PL_CHARS for c in letters) / max(1, len(letters)) * 100
    )
    en = sum(w in _EN_WORDS for w in words)
    if pl > en * 1.2:
        return "pl"
    if en > pl * 1.2:
        return "en"
    return None


def mentions(text: str, *names: str | None) -> bool:
    low = text.casefold()
    return any(n and re.search(rf"(?<!\w){re.escape(n.casefold())}(?!\w)", low) for n in names)


def deterministic_review(draft: Draft, match: MatchReport) -> tuple[list[ReviewIssue], float | None]:
    issues: list[ReviewIssue] = []
    if len(draft.cv_markdown.split()) < 120:
        issues.append(
            ReviewIssue(severity="blocker", category="format", message="The CV is missing or far too short.")
        )
    if not draft.recruiter_message.strip():
        issues.append(
            ReviewIssue(severity="blocker", category="format", message="The recruiter message is missing.")
        )
    elif draft.message_words > MAX_MESSAGE_WORDS:
        issues.append(
            ReviewIssue(
                severity="major",
                category="length",
                message=f"The message has {draft.message_words} words; keep it at most {MAX_MESSAGE_WORDS}.",
            )
        )
    for name, text in (("CV", draft.cv_markdown), ("message", draft.recruiter_message)):
        lang = detect_language(text)
        if lang and lang != draft.language:
            issues.append(
                ReviewIssue(
                    severity="blocker",
                    category="language",
                    message=f"The {name} is written in {LANG_NAME.get(lang, lang)}, expected {LANG_NAME[draft.language]}.",
                )
            )
    matched = [r for r in match.requirements if r.status != "missing" and not r.nice_to_have]
    # A transferable requirement is covered when the CV names the skill that transfers (LangChain for LangGraph).
    covered = [
        r
        for r in matched
        if mentions(
            draft.cv_markdown, r.requirement, r.canonical, *(r.graph_path.nodes[1:2] if r.graph_path else [])
        )
    ]
    coverage = len(covered) / len(matched) if matched else None
    if coverage is not None and coverage < 0.8:
        absent = [r.requirement for r in matched if r not in covered]
        issues.append(
            ReviewIssue(
                severity="major",
                category="coverage",
                message=f"Mention the matched requirements the CV leaves out: {', '.join(absent)}.",
            )
        )
    for r in match.requirements:
        if r.status == "missing" and mentions(draft.cv_markdown, r.requirement, r.canonical):
            issues.append(
                ReviewIssue(
                    severity="major",
                    category="grounding",
                    quote=r.requirement,
                    message=f"The CV mentions {r.requirement}, which the profile has no evidence for. Remove it.",
                )
            )
    return issues, coverage


def contact_check(draft: Draft, state: OfferState) -> tuple[list[ReviewIssue], list[GuardrailEvent]]:
    """Output guardrail: contact details in the draft must be the candidate's own (from the profile), never a
    recruiter's or anyone else's from the offer (spec §12)."""
    # own: the profile, the evidence, and whatever the candidate typed as feedback ("use my new number …")
    own = [
        state.get("profile_cv") or "",
        state.get("human_feedback") or "",
        *(e.text for e in state.get("evidence", [])),
    ]
    leaked = foreign_contacts([draft.cv_markdown, draft.recruiter_message], own)
    if not leaked:
        return [], []
    block = get_guardrails_config().output.foreign_contacts == "block"
    masked = ", ".join(mask(k, v) for k, v in leaked)
    issue = ReviewIssue(
        severity="blocker" if block else "minor",
        category="privacy",
        message=f"Remove contact details that are not the candidate's own: {masked}.",
    )
    event = GuardrailEvent(
        kind="output_contact",
        action="blocked" if block else "flagged",
        node="reviewer",
        count=len(leaked),
        rules=sorted({k for k, _ in leaked}),
        detail=f"The draft contained {len(leaked)} contact detail(s) that are not in the candidate's profile.",
    )
    return [issue], [event]


@traced("reviewer")
async def reviewer(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    draft, match = state.get("draft"), state.get("match")
    assert draft is not None and match is not None
    rounds = state.get("review_rounds", 0) + 1
    issues, coverage = deterministic_review(draft, match)
    privacy_issues, events = contact_check(draft, state)
    issues += privacy_issues
    reg = EvidenceRegistry(state.get("evidence", []))
    fixed = [
        f"Required language: {LANG_NAME[draft.language]}",
        f"<match_report>\n{match_block(match, reg)}\n</match_report>",
        f"<base_cv>\n{state.get('profile_cv') or ''}\n</base_cv>",
        f"<draft>\n<cv>\n{escape_tags(draft.cv_markdown)}\n</cv>\n"
        f"<message>\n{escape_tags(draft.recruiter_message)}\n</message>\n</draft>",
    ]
    evidence = reg.render(
        max_chars=1200,
        limit=30,
        budget_tokens=remaining(context_budget("review", **llm_args(state)), load_prompt("review"), *fixed),
        prefer=[c for r in match.requirements for c in r.evidence_chunk_ids],
    )
    content = "\n\n".join([*fixed[:3], f"<evidence>\n{evidence}\n</evidence>", fixed[3]])
    res = await get_structured("review", ReviewAssessment, **llm_args(state)).ainvoke(
        lambda provider: [
            SystemMessage(content=load_prompt("review", provider)),
            HumanMessage(content=content),
        ]
    )
    assessment = res.value
    issues += assessment.issues
    quoted = {(i.quote or "").casefold() for i in issues}
    for claim in (c.strip() for c in assessment.unsupported_claims):
        if claim and claim.casefold() not in quoted:
            issues.append(
                ReviewIssue(
                    severity="major",
                    category="grounding",
                    quote=claim,
                    message="Unsupported by the profile; remove or rephrase to what the evidence states.",
                )
            )
    unique: dict[tuple[str, str, str], ReviewIssue] = {}
    for i in issues:
        unique.setdefault((i.severity, i.message.strip().casefold(), (i.quote or "").casefold()), i)
    issues = list(unique.values())
    passed = not any(i.severity in ("blocker", "major") for i in issues)
    review = Review(
        passed=passed,
        issues=issues,
        grounding_score=assessment.grounding_score,
        coverage=coverage,
        round=rounds,
    )
    note = f"reviewer: round {rounds} — {'passed' if passed else 'needs changes'} ({len(issues)} issues)"
    return {
        "review": review,
        "review_rounds": rounds,
        "usage": res.usage,
        "messages": [AIMessage(note)],
        "guardrail_events": events,
    }
