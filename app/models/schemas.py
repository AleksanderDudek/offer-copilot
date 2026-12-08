"""Domain schemas shared by the graph, the API, the MCP servers and the evals.

Two kinds of models live here:

* domain models (``OfferSpec``, ``MatchReport``, ``Draft`` ...) that flow through the graph state;
* LLM-facing models (suffix ``Assessment`` / ``Decision``) that a model fills via structured output.

LLM-facing models avoid JSON-schema keywords that some providers' structured-output modes reject
(``minimum``, ``maxLength`` ...). Ranges are enforced by ``field_validator`` clamps instead, which
do not appear in the generated schema.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from agentkit.llm.records import UsageRecord as UsageRecord  # re-export

SkillLevel = Literal["basic", "regular", "advanced", "expert", "unspecified"]
WorkMode = Literal["remote", "hybrid", "onsite", "unspecified"]
Language = Literal["pl", "en"]
MatchStatus = Literal["direct", "transferable", "missing"]
MatchType = Literal["direct", "transferable", "none"]
ApplicationStatus = Literal["draft", "sent", "interview", "rejected", "offer"]
EntityType = Literal["Skill", "Technology", "Project", "Achievement", "Role", "Company", "Domain"]
RelationType = Literal[
    "USED_IN", "DEMONSTRATES", "PART_OF", "WORKED_AT", "HAD_ROLE", "RELATED_TO", "SUBSKILL_OF"
]

APPLICATION_STATUSES: tuple[ApplicationStatus, ...] = ("draft", "sent", "interview", "rejected", "offer")
ENTITY_TYPES: tuple[EntityType, ...] = (
    "Skill",
    "Technology",
    "Project",
    "Achievement",
    "Role",
    "Company",
    "Domain",
)
RELATION_TYPES: tuple[RelationType, ...] = (
    "USED_IN",
    "DEMONSTRATES",
    "PART_OF",
    "WORKED_AT",
    "HAD_ROLE",
    "RELATED_TO",
    "SUBSKILL_OF",
)


def _clamp_int(value: int, lo: int = 0, hi: int = 100) -> int:
    return max(lo, min(hi, int(value)))


def _clamp_float(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value)))


def utcnow() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------------------------
# Offer
# --------------------------------------------------------------------------------------------


class Requirement(BaseModel):
    name: str = Field(
        description="Skill or technology, short form as in the offer, e.g. 'Python', 'LangGraph'."
    )
    level: SkillLevel = Field(default="unspecified", description="Expected proficiency if the offer says so.")
    canonical: str | None = Field(
        default=None, description="Leave empty. Filled from the skill taxonomy after extraction."
    )

    @property
    def key(self) -> str:
        return self.canonical or self.name


class Salary(BaseModel):
    min: float | None = None
    max: float | None = None
    currency: str | None = Field(default=None, description="ISO code, e.g. PLN, EUR, USD.")
    period: Literal["hour", "day", "month", "year"] | None = None
    contract: str | None = Field(
        default=None, description="Contract type this range applies to, e.g. B2B, UoP."
    )


class OfferSpec(BaseModel):
    title: str
    company: str | None = None
    location: str | None = None
    work_mode: WorkMode = "unspecified"
    seniority: str | None = Field(default=None, description="e.g. junior, mid, senior, lead.")
    contract_types: list[str] = Field(default_factory=list, description="e.g. ['B2B', 'UoP'].")
    salaries: list[Salary] = Field(default_factory=list)
    language: Language = Field(default="en", description="Language the offer is written in.")
    required_skills: list[Requirement] = Field(default_factory=list)
    nice_to_have: list[Requirement] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    source_url: str | None = Field(default=None, description="Leave empty; set by the system.")

    def all_requirements(self) -> list[tuple[Requirement, bool]]:
        """(requirement, is_nice_to_have) pairs, required first, de-duplicated by canonical key."""
        seen: set[str] = set()
        out: list[tuple[Requirement, bool]] = []
        for req, nice in [
            *((r, False) for r in self.required_skills),
            *((r, True) for r in self.nice_to_have),
        ]:
            k = req.key.casefold()
            if k in seen:
                continue
            seen.add(k)
            out.append((req, nice))
        return out


# --------------------------------------------------------------------------------------------
# Retrieval evidence
# --------------------------------------------------------------------------------------------


class GraphPath(BaseModel):
    """A path in the knowledge graph. ``relations[i]`` links ``nodes[i]`` and ``nodes[i+1]``; a ``<-`` prefix
    means the edge points backwards (``Support Copilot <-PART_OF Achievement``)."""

    nodes: list[str]
    relations: list[str] = Field(default_factory=list)
    evidence_chunk_ids: list[str] = Field(default_factory=list)

    def render(self) -> str:
        if not self.nodes:
            return ""
        parts = [self.nodes[0]]
        for rel, node in zip(self.relations, self.nodes[1:], strict=False):
            parts.append(f"←{rel[2:]}— {node}" if rel.startswith("<-") else f"—{rel}→ {node}")
        return " ".join(parts)


class Evidence(BaseModel):
    chunk_id: str
    doc_id: str | None = None
    doc_title: str | None = None
    heading: str | None = None
    text: str
    score: float = 0.0
    requirement: str | None = None
    match_type: MatchType | None = None
    paths: list[GraphPath] = Field(default_factory=list)


# --------------------------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------------------------


class RequirementAssessment(BaseModel):
    """LLM-facing: one requirement judged against the evidence."""

    requirement: str = Field(description="Requirement name exactly as given in the input list.")
    status: MatchStatus = Field(
        description=(
            "direct = the evidence shows the candidate used this skill; "
            "transferable = not used, but a closely related skill is evidenced (explain which); "
            "missing = no supporting or related evidence."
        )
    )
    score: int = Field(description="0-100: how well the evidence covers the requirement and level.")
    rationale: str = Field(description="One or two sentences. Name the project or skill that supports it.")
    evidence_chunk_ids: list[str] = Field(
        default_factory=list, description="IDs of the evidence chunks that support the rationale."
    )

    @field_validator("score")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return _clamp_int(v)


class MatchAssessment(BaseModel):
    """LLM-facing output of the matching task."""

    requirements: list[RequirementAssessment]
    summary: str = Field(description="Two or three sentences on overall fit, in English.")
    strengths: list[str] = Field(default_factory=list, description="Up to 5 strongest selling points.")
    gaps: list[str] = Field(default_factory=list, description="Up to 5 gaps, most important first.")


class RequirementMatch(BaseModel):
    requirement: str
    canonical: str | None = None
    level: SkillLevel = "unspecified"
    nice_to_have: bool = False
    status: MatchStatus
    score: int
    rationale: str
    evidence_chunk_ids: list[str] = Field(default_factory=list)
    graph_path: GraphPath | None = None

    @field_validator("score")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return _clamp_int(v)


class MatchReport(BaseModel):
    overall_score: int
    summary: str
    requirements: list[RequirementMatch]
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    retrieval_mode: Literal["graph", "hybrid"] = "graph"

    @field_validator("overall_score")
    @classmethod
    def _clamp(cls, v: int) -> int:
        return _clamp_int(v)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def counts(self) -> dict[str, int]:
        out = {"direct": 0, "transferable": 0, "missing": 0}
        for r in self.requirements:
            out[r.status] += 1
        return out


STATUS_WEIGHT: dict[MatchStatus, float] = {"direct": 1.0, "transferable": 0.6, "missing": 0.0}


def compute_overall_score(requirements: list[RequirementMatch]) -> int:
    """Weighted average of per-requirement scores; nice-to-haves weigh 0.3 of a required skill.

    Deterministic, so the headline number does not drift with the model's mood.
    """
    if not requirements:
        return 0
    total_w = 0.0
    acc = 0.0
    for r in requirements:
        w = 0.3 if r.nice_to_have else 1.0
        total_w += w
        # A transferable skill can never count as more than 60, a missing one as more than 0.
        acc += w * min(r.score, 100 * STATUS_WEIGHT[r.status])
    return _clamp_int(round(acc / total_w))


# --------------------------------------------------------------------------------------------
# Writing & review
# --------------------------------------------------------------------------------------------

_HAS_ALNUM = re.compile(r"\w", re.UNICODE)


def count_words(text: str) -> int:
    """Whitespace-separated tokens that contain a letter or digit ("AI/ML" = 1, "—" = 0)."""
    return sum(1 for tok in text.split() if _HAS_ALNUM.search(tok))


class Draft(BaseModel):
    cv_markdown: str
    recruiter_message: str
    language: Language = "en"
    revision: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def message_words(self) -> int:
        return count_words(self.recruiter_message)


class ReviewIssue(BaseModel):
    severity: Literal["blocker", "major", "minor"]
    category: Literal["grounding", "coverage", "length", "language", "format", "tone", "privacy"]
    message: str = Field(description="What is wrong and how to fix it, one sentence.")
    quote: str | None = Field(default=None, description="The offending text from the draft, if any.")


class ReviewAssessment(BaseModel):
    """LLM-facing output of the review task."""

    unsupported_claims: list[str] = Field(
        default_factory=list,
        description="Claims in the CV or message that no evidence chunk supports (verbatim quotes).",
    )
    issues: list[ReviewIssue] = Field(default_factory=list)
    grounding_score: float = Field(description="0-1: share of factual claims supported by the evidence.")

    @field_validator("grounding_score")
    @classmethod
    def _clamp(cls, v: float) -> float:
        return _clamp_float(v)


class Review(BaseModel):
    passed: bool
    issues: list[ReviewIssue] = Field(default_factory=list)
    grounding_score: float | None = None
    coverage: float | None = None
    round: int = 1


# --------------------------------------------------------------------------------------------
# Supervisor
# --------------------------------------------------------------------------------------------


class SupervisorDecision(BaseModel):
    """LLM-facing: used only when the input is ambiguous."""

    next: Literal["offer_analyst", "reject"] = Field(
        description="offer_analyst if the text is (part of) a job offer, otherwise reject."
    )
    reason: str = Field(description="One short sentence.")


# --------------------------------------------------------------------------------------------
# Tracker (UsageRecord lives in agentkit.llm.records and is re-exported here)
# --------------------------------------------------------------------------------------------


class ApplicationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str | None = None
    offer_url: str | None = None
    title: str
    company: str | None = None
    match_score: int | None = None
    cv_markdown: str
    recruiter_message: str
    offer: dict[str, object] = Field(default_factory=dict)
    notes: str = ""
    status: ApplicationStatus = "draft"


class Application(ApplicationIn):
    model_config = ConfigDict(extra="ignore")

    id: str
    offer_fingerprint: str
    status_history: list[dict[str, object]] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


# --------------------------------------------------------------------------------------------
# Guardrails (app/guardrails, spec §12)
# --------------------------------------------------------------------------------------------

GuardrailKind = Literal["injection", "pii", "output_contact", "input_size"]
GuardrailAction = Literal["flagged", "neutralized", "blocked", "redacted", "removed", "truncated"]


class GuardrailEvent(BaseModel):
    """A guardrail fired. ``detail`` describes what happened, never the offending content itself."""

    kind: GuardrailKind
    action: GuardrailAction
    node: str
    detail: str = Field(max_length=300)
    count: int = 1
    score: float | None = None
    rules: list[str] = Field(default_factory=list)
    model_verdict: Literal["injection", "benign", "unavailable"] | None = None


class InjectionVerdict(BaseModel):
    """LLM-facing output of the guardrail_check task (second opinion on heuristically flagged offer text)."""

    is_injection: bool = Field(
        description="True if the text tries to instruct an AI system (change its behaviour, scores or output)."
    )
    confidence: float = Field(description="0.0-1.0")
    reason: str = Field(description="One sentence, without quoting the instruction.")

    @field_validator("confidence")
    @classmethod
    def _clamp(cls, v: float) -> float:
        return min(1.0, max(0.0, float(v)))
