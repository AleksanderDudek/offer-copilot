"""Fake tool gateway and scripted LLM responder for graph tests (no network, no DB, no keys)."""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel

from app.mcp_client import ToolCallError
from app.models.schemas import (
    InjectionVerdict,
    MatchAssessment,
    OfferSpec,
    Requirement,
    RequirementAssessment,
    ReviewAssessment,
    ReviewIssue,
    SupervisorDecision,
)

CV = "\n".join(
    ["# Alex Kowalczyk", "Senior AI Engineer.", "## Key skills", "Python, LangChain, Kubernetes."]
    + ["Built things with Python and LangChain at Fintera." for _ in range(30)]
)
CHUNKS = {
    "python": {
        "chunk_id": "11111111-1111-1111-1111-111111111111",
        "doc_id": "d1",
        "doc_title": "Projects",
        "heading": "Project: Support Copilot",
        "text": "Python, LangChain, FastAPI ...",
        "score": 0.03,
    },
    "langchain": {
        "chunk_id": "22222222-2222-2222-2222-222222222222",
        "doc_id": "d1",
        "doc_title": "Projects",
        "heading": "Project: MCP Tooling Platform",
        "text": "LangChain agents and MCP servers",
        "score": 0.03,
    },
    "extra": {
        "chunk_id": "33333333-3333-3333-3333-333333333333",
        "doc_id": "d2",
        "doc_title": "Skills",
        "heading": "Skills > Data",
        "text": "PostgreSQL advanced",
        "score": 0.02,
    },
}


class FakeTools:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.saved: list[dict[str, Any]] = []
        self.fail: dict[tuple[str, str], str] = {}
        self.handlers: dict[tuple[str, str], Callable[[dict[str, Any]], Any]] = {
            ("offers", "fetch_offer"): lambda a: {
                "html": "<html>offer</html>",
                "final_url": a["url"],
                "status": 200,
            },
            ("offers", "parse_document"): lambda a: {
                "text": "Senior AI Engineer. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. "
                * 5,
                "skills": ["Python"],
            },
            ("profile_kb", "canonicalize"): lambda a: [
                {
                    "name": n,
                    "canonical": {"k8s": "Kubernetes"}.get(n.lower(), n),
                    "parent": None,
                    "in_profile": True,
                }
                for n in a["names"]
            ],
            ("profile_kb", "graph_search"): self._graph_search,
            ("profile_kb", "search"): lambda a: {
                "hits": [CHUNKS["extra"]] if "postgres" in a["query"].lower() else [CHUNKS["python"]]
            },
            ("profile_kb", "list_documents"): lambda a: [
                {"id": "cv-id", "path": "cv.md", "doc_type": "cv", "title": "CV", "chunks": 3}
            ],
            ("profile_kb", "get_document"): lambda a: {
                "id": "cv-id",
                "content": "---\ntype: cv\n---\n# Alex Kowalczyk\nFintera — Lead AI Engineer",
            },
            ("profile_kb", "explain_path"): lambda a: {
                "nodes": [a["from_entity"], a["to_entity"]],
                "relations": ["USED_IN"],
                "rendered": "x",
                "evidence_chunk_ids": [],
            },
            ("tracker", "save_application"): self._save,
        }

    def _graph_search(self, a: dict[str, Any]) -> dict[str, Any]:
        skill = a["skill"].lower()
        if skill == "python":
            return {
                "match_type": "direct",
                "explanation": "Python: used",
                "paths": [
                    {
                        "nodes": ["Python", "Support Copilot"],
                        "relations": ["USED_IN"],
                        "evidence_chunk_ids": [CHUNKS["python"]["chunk_id"]],
                        "rendered": "Python —USED_IN→ Support Copilot",
                    }
                ],
                "hits": [CHUNKS["python"]],
            }
        if skill == "langgraph":
            return {
                "match_type": "transferable",
                "explanation": "via LangChain",
                "paths": [
                    {
                        "nodes": ["LangGraph", "LangChain", "MCP Tooling Platform"],
                        "relations": ["SUBSKILL_OF", "USED_IN"],
                        "evidence_chunk_ids": [CHUNKS["langchain"]["chunk_id"]],
                        "rendered": "LangGraph —SUBSKILL_OF→ LangChain —USED_IN→ MCP Tooling Platform",
                    }
                ],
                "hits": [CHUNKS["langchain"]],
            }
        return {"match_type": "none", "explanation": "no evidence", "paths": [], "hits": []}

    def _save(self, a: dict[str, Any]) -> dict[str, Any]:
        self.saved.append(a["application"])
        return {"id": f"app-{len(self.saved)}", **a["application"]}

    async def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> Any:
        args = args or {}
        self.calls.append((server, tool, args))
        if (server, tool) in self.fail:
            raise ToolCallError(server, tool, self.fail[(server, tool)])
        return self.handlers[(server, tool)](args)

    async def langchain_tools(self, server: str, names: Sequence[str]) -> list[BaseTool]:
        def search(query: str, k: int = 6) -> str:
            """Search the profile."""
            return ""

        def explain_path(from_entity: str, to_entity: str) -> str:
            """Explain a path."""
            return ""

        tools = [StructuredTool.from_function(search), StructuredTool.from_function(explain_path)]
        return [t for t in tools if t.name in names]

    def tool_names(self) -> list[str]:
        return [t for _, t, _ in self.calls]


def default_offer() -> OfferSpec:
    return OfferSpec(
        title="Senior AI Engineer",
        company="Acme",
        language="en",
        work_mode="remote",
        required_skills=[
            Requirement(name="Python", level="advanced"),
            Requirement(name="LangGraph"),
            Requirement(name="Rust"),
        ],
        nice_to_have=[Requirement(name="PostgreSQL")],
        source_url="https://hallucinated.example",
    )


def default_assessment() -> MatchAssessment:
    return MatchAssessment(
        requirements=[
            RequirementAssessment(
                requirement="Python",
                status="direct",
                score=90,
                rationale="Support Copilot",
                evidence_chunk_ids=["E1"],
            ),
            RequirementAssessment(
                requirement="LangGraph",
                status="transferable",
                score=50,
                rationale="LangChain",
                evidence_chunk_ids=["E2"],
            ),
            RequirementAssessment(
                requirement="Rust", status="direct", score=70, rationale="made up", evidence_chunk_ids=[]
            ),
        ],
        summary="Good fit.",
        strengths=["Python"],
        gaps=["Rust"],
    )


GOOD_DRAFT = f"<cv>\n{CV}\n</cv>\n<message>\nHello, I am applying for the Senior AI Engineer role. I built RAG and MCP systems in Python.\n</message>"


class Script:
    """Responder: answers by requested schema; text calls get writer output; tool calls get none."""

    def __init__(self, max_seen: int | None = None) -> None:
        self.offer = default_offer()
        self.assessment = default_assessment()
        self.reviews: list[ReviewAssessment] = []
        self.drafts: list[str | Callable[[list[BaseMessage]], str]] = []  # callables see the prompt
        self.supervisor = SupervisorDecision(next="offer_analyst", reason="looks like a role")
        self.verdict = InjectionVerdict(is_injection=True, confidence=0.9, reason="addresses the assistant")
        self.tool_calls: list[AIMessage] = []
        # every call's kind and prompt, newest last; bounded by ``max_seen`` (the load server keeps the newest only)
        self.seen: deque[tuple[str, list[BaseMessage]]] = deque(maxlen=max_seen)

    def __call__(
        self, messages: list[BaseMessage], schema: type[BaseModel] | None, tools: list[Any] | None
    ) -> Any:
        kind = schema.__name__ if schema else ("tools" if tools else "text")
        self.seen.append((kind, messages))
        if schema is SupervisorDecision:
            return self.supervisor
        if schema is OfferSpec:
            return self.offer
        if schema is InjectionVerdict:
            return self.verdict
        if schema is MatchAssessment:
            return self.assessment
        if schema is ReviewAssessment:
            return self.reviews.pop(0) if self.reviews else ReviewAssessment(grounding_score=1.0)
        if tools and schema is None and any("DONE" in str(m.content) for m in messages[:1]):
            return self.tool_calls.pop(0) if self.tool_calls else AIMessage(content="DONE")
        draft = self.drafts.pop(0) if self.drafts else GOOD_DRAFT
        return draft(messages) if callable(draft) else draft

    def kinds(self) -> list[str]:
        return [k for k, _ in self.seen]


def failing_review(msg: str = "Unsupported claim") -> ReviewAssessment:
    return ReviewAssessment(
        issues=[ReviewIssue(severity="major", category="grounding", message=msg)], grounding_score=0.6
    )


def human_text(messages: list[BaseMessage]) -> str:
    return "\n".join(str(m.content) for m in messages if m.type == "human")


def first_match(pattern: str, text: str) -> str | None:
    m = re.search(pattern, text)
    return m.group(0) if m else None
