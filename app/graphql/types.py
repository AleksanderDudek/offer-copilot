"""GraphQL types (specs/010). Built from the same dicts the REST endpoints return (``RunManager.get`` / ``list``,
the tracker's rows), so both APIs show the same values; only the field names are camelCase here."""

from __future__ import annotations

from typing import Any

import strawberry
from strawberry.scalars import JSON

from app.graphql.context import GqlInfo
from app.models.schemas import GraphPath as GraphPathModel


@strawberry.type
class GraphPath:
    nodes: list[str]
    relations: list[str]
    evidence_chunk_ids: list[str]

    @strawberry.field(description="The path as text, e.g. 'LangGraph -SUBSKILL_OF-> LangChain'.")
    def rendered(self) -> str:
        return GraphPathModel(
            nodes=self.nodes, relations=self.relations, evidence_chunk_ids=self.evidence_chunk_ids
        ).render()

    @staticmethod
    def of(d: dict[str, Any] | None) -> GraphPath | None:
        if not d:
            return None
        return GraphPath(
            nodes=list(d.get("nodes", [])),
            relations=list(d.get("relations", [])),
            evidence_chunk_ids=list(d.get("evidence_chunk_ids", [])),
        )


@strawberry.type
class Evidence:
    chunk_id: str
    doc_id: str | None
    doc_title: str | None
    heading: str | None
    text: str
    score: float
    requirement: str | None
    match_type: str | None

    @staticmethod
    def of(d: dict[str, Any]) -> Evidence:
        return Evidence(
            chunk_id=d["chunk_id"],
            doc_id=d.get("doc_id"),
            doc_title=d.get("doc_title"),
            heading=d.get("heading"),
            text=d.get("text", ""),
            score=float(d.get("score") or 0.0),
            requirement=d.get("requirement"),
            match_type=d.get("match_type"),
        )


@strawberry.type
class RequirementMatch:
    requirement: str
    canonical: str | None
    level: str
    nice_to_have: bool
    status: str
    score: int
    rationale: str
    evidence_chunk_ids: list[str]
    path: GraphPath | None
    _evidence: strawberry.Private[dict[str, dict[str, Any]]]

    @strawberry.field(description="The cited evidence chunks (text and source).")
    def evidence(self) -> list[Evidence]:
        return [Evidence.of(self._evidence[c]) for c in self.evidence_chunk_ids if c in self._evidence]


@strawberry.type
class Match:
    overall_score: int
    summary: str
    strengths: list[str]
    gaps: list[str]
    retrieval_mode: str
    counts: JSON
    requirements: list[RequirementMatch]

    @staticmethod
    def of(d: dict[str, Any] | None, evidence: dict[str, dict[str, Any]]) -> Match | None:
        if not d:
            return None
        return Match(
            overall_score=d["overall_score"],
            summary=d.get("summary", ""),
            strengths=list(d.get("strengths", [])),
            gaps=list(d.get("gaps", [])),
            retrieval_mode=d.get("retrieval_mode", "graph"),
            counts=d.get("counts", {}),
            requirements=[
                RequirementMatch(
                    requirement=r["requirement"],
                    canonical=r.get("canonical"),
                    level=r.get("level", "unspecified"),
                    nice_to_have=bool(r.get("nice_to_have")),
                    status=r["status"],
                    score=r["score"],
                    rationale=r.get("rationale", ""),
                    evidence_chunk_ids=list(r.get("evidence_chunk_ids", [])),
                    path=GraphPath.of(r.get("graph_path")),
                    _evidence=evidence,
                )
                for r in d.get("requirements", [])
            ],
        )


@strawberry.type
class OfferRequirement:
    name: str
    canonical: str | None
    level: str


@strawberry.type
class Offer:
    title: str
    company: str | None
    location: str | None
    seniority: str | None
    work_mode: str
    language: str
    source_url: str | None
    contract_types: list[str]
    responsibilities: list[str]
    required_skills: list[OfferRequirement]
    nice_to_have: list[OfferRequirement]
    salaries: JSON

    @staticmethod
    def of(d: dict[str, Any] | None) -> Offer | None:
        if not d:
            return None

        def reqs(items: list[dict[str, Any]]) -> list[OfferRequirement]:
            return [
                OfferRequirement(
                    name=r["name"], canonical=r.get("canonical"), level=r.get("level", "unspecified")
                )
                for r in items
            ]

        return Offer(
            title=d["title"],
            company=d.get("company"),
            location=d.get("location"),
            seniority=d.get("seniority"),
            work_mode=d.get("work_mode", "unspecified"),
            language=d.get("language", "en"),
            source_url=d.get("source_url"),
            contract_types=list(d.get("contract_types", [])),
            responsibilities=list(d.get("responsibilities", [])),
            required_skills=reqs(d.get("required_skills", [])),
            nice_to_have=reqs(d.get("nice_to_have", [])),
            salaries=d.get("salaries", []),
        )


@strawberry.type
class Draft:
    cv_markdown: str
    recruiter_message: str
    language: str
    revision: int
    message_words: int

    @staticmethod
    def of(d: dict[str, Any] | None) -> Draft | None:
        if not d:
            return None
        return Draft(
            cv_markdown=d["cv_markdown"],
            recruiter_message=d["recruiter_message"],
            language=d.get("language", "en"),
            revision=d.get("revision", 0),
            message_words=d.get("message_words", 0),
        )


@strawberry.type
class UsageTotals:
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: int


@strawberry.type
class Usage:
    total: UsageTotals
    by_task: JSON
    by_model: JSON

    @staticmethod
    def of(d: dict[str, Any]) -> Usage:
        t = d.get("total", {})
        return Usage(
            total=UsageTotals(
                calls=int(t.get("calls", 0)),
                input_tokens=int(t.get("input_tokens", 0)),
                output_tokens=int(t.get("output_tokens", 0)),
                cost_usd=float(t.get("cost_usd", 0.0)),
                latency_ms=int(t.get("latency_ms", 0)),
            ),
            by_task=d.get("by_task", {}),
            by_model=d.get("by_model", {}),
        )


@strawberry.type
class Run:
    run_id: strawberry.ID
    status: str
    mode: str
    error: str | None
    created_at: str
    updated_at: str
    input: str
    file_ref: str | None
    model_profile: str | None
    model_overrides: JSON
    options: JSON
    trace_url: str | None
    next: list[str]
    awaiting: JSON | None = strawberry.field(description="The pause payload (triage or approval), if any.")
    offer: Offer | None
    match: Match | None
    evidence: list[Evidence]
    draft: Draft | None
    review: JSON | None
    review_rounds: int
    human_revisions: int
    decision: str | None
    approved: bool | None
    application_id: str | None
    usage: Usage

    @staticmethod
    def of(d: dict[str, Any]) -> Run:
        evidence = {e["chunk_id"]: e for e in d.get("evidence", [])}
        return Run(
            run_id=strawberry.ID(d["run_id"]),
            status=d["status"],
            mode=d.get("mode", "full"),
            error=d.get("error"),
            created_at=d["created_at"],
            updated_at=d["updated_at"],
            input=d["input"],
            file_ref=d.get("file_ref"),
            model_profile=d.get("model_profile"),
            model_overrides=JSON(d.get("model_overrides") or {}),
            options=JSON(d.get("options") or {}),
            trace_url=d.get("trace_url"),
            next=list(d.get("next", [])),
            awaiting=d.get("awaiting"),
            offer=Offer.of(d.get("offer")),
            match=Match.of(d.get("match"), evidence),
            evidence=[Evidence.of(e) for e in d.get("evidence", [])],
            draft=Draft.of(d.get("draft")),
            review=d.get("review"),
            review_rounds=d.get("review_rounds", 0),
            human_revisions=d.get("human_revisions", 0),
            decision=d.get("decision"),
            approved=d.get("approved"),
            application_id=d.get("application_id"),
            usage=Usage.of(d.get("usage", {})),
        )


@strawberry.type
class RunSummary:
    run_id: strawberry.ID
    status: str
    mode: str
    title: str | None
    company: str | None
    match_score: int | None
    cost_usd: float
    error: str | None
    created_at: str
    input: str
    file_ref: str | None

    @strawberry.field(description="The whole run (offer, match, draft …); batched across the list.")
    async def detail(self, info: GqlInfo) -> Run | None:
        d = await info.context.loaders.run_detail.load(str(self.run_id))
        return Run.of(d) if d else None

    @staticmethod
    def of(d: dict[str, Any]) -> RunSummary:
        created = d["created_at"]
        return RunSummary(
            run_id=strawberry.ID(d["run_id"]),
            status=d["status"],
            mode=d.get("mode", "full"),
            title=d.get("title"),
            company=d.get("company"),
            match_score=d.get("match_score"),
            cost_usd=float(d.get("cost_usd") or 0.0),
            error=d.get("error"),
            created_at=created if isinstance(created, str) else created.isoformat(),
            input=d.get("input", ""),
            file_ref=d.get("file_ref"),
        )


@strawberry.type
class Application:
    id: strawberry.ID
    run_id: str | None
    offer_url: str | None
    title: str
    company: str | None
    status: str
    match_score: int | None
    cv_markdown: str
    recruiter_message: str
    notes: str
    status_history: JSON
    created_at: str
    updated_at: str

    @strawberry.field(description="The run that produced this application, if it still exists.")
    async def run(self, info: GqlInfo) -> RunSummary | None:
        if not self.run_id:
            return None
        row = await info.context.loaders.run_summary.load(self.run_id)
        return RunSummary.of(row) if row else None

    @staticmethod
    def of(d: dict[str, Any]) -> Application:
        return Application(
            id=strawberry.ID(str(d["id"])),
            run_id=d.get("run_id"),
            offer_url=d.get("offer_url"),
            title=d["title"],
            company=d.get("company"),
            status=d["status"],
            match_score=d.get("match_score"),
            cv_markdown=d.get("cv_markdown", ""),
            recruiter_message=d.get("recruiter_message", ""),
            notes=d.get("notes", ""),
            status_history=d.get("status_history", []),
            created_at=str(d.get("created_at", "")),
            updated_at=str(d.get("updated_at", "")),
        )


@strawberry.type
class RunEvent:
    seq: int | None = strawberry.field(description="Null for live-only events (draftDelta).")
    type: str
    ts: str
    data: JSON


@strawberry.type
class ModelTask:
    task: str
    model: str
    fallbacks: list[str]
    requires: list[str]


@strawberry.type
class StartedRun:
    run_id: strawberry.ID
    status: str


@strawberry.input
class StartRunInput:
    input: str | None = None
    file_ref: str | None = None
    mode: str = "full"
    model_profile: str | None = None
    model_overrides: JSON | None = None
    options: JSON | None = None


@strawberry.input
class DraftEdits:
    cv_markdown: str | None = None
    recruiter_message: str | None = None
