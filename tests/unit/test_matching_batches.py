"""specs/009 AC4: long offers are assessed in parallel batches and merged into one report; short ones in one call."""

from __future__ import annotations

import re
from typing import Any

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agentkit.llm.fake import FakeChatModel
from app.graph.builder import build_graph
from app.graph.checkpoint import make_serde
from app.graph.nodes.profile_matcher import merge_reports, split_batches
from app.graph.state import GraphContext
from app.models.schemas import MatchReport, RequirementMatch
from tests.graph_fakes import FakeTools, Script

URL = "https://justjoin.it/job-offer/acme-senior-ai-engineer"


@pytest.mark.parametrize(
    ("n", "size", "expected"),
    [
        (4, 0, [(0, 4)]),
        (4, 12, [(0, 4)]),
        (12, 12, [(0, 12)]),
        (13, 12, [(0, 13)]),  # a lone last requirement joins the batch before it
        (14, 12, [(0, 12), (12, 14)]),
        (25, 8, [(0, 8), (8, 16), (16, 25)]),
        (0, 5, [(0, 0)]),
    ],
)
def test_split_batches(n: int, size: int, expected: list[tuple[int, int]]) -> None:
    batches = split_batches(n, size)
    assert [(b.start, b.stop) for b in batches] == expected
    assert [i for b in batches for i in b] == list(range(n))


def _req(name: str, status: str, score: int) -> RequirementMatch:
    return RequirementMatch(requirement=name, status=status, score=score, rationale="r")  # type: ignore[arg-type]


def test_merge_keeps_order_and_rescores() -> None:
    a = MatchReport(
        overall_score=90,
        summary="Strong in Python.",
        requirements=[_req("Python", "direct", 90)],
        strengths=["Python", "RAG"],
        gaps=[],
        retrieval_mode="graph",
    )
    b = MatchReport(
        overall_score=0,
        summary="No Rust.",
        requirements=[_req("Rust", "missing", 0)],
        strengths=["python"],
        gaps=["Rust"],
        retrieval_mode="graph",
    )
    merged = merge_reports([a, b])
    assert [r.requirement for r in merged.requirements] == ["Python", "Rust"]
    assert merged.summary == "Strong in Python. No Rust."
    assert merged.strengths == ["Python", "RAG"] and merged.gaps == ["Rust"]  # "python" is a duplicate
    assert 0 < merged.overall_score < 90


async def _match(tools: FakeTools, batch_size: int, thread: str) -> dict[str, Any]:
    graph = build_graph(InMemorySaver(serde=make_serde()), interrupt_before=["writer"])
    config = {"configurable": {"thread_id": thread}, "recursion_limit": 40}
    state = {"run_id": thread, "input": URL, "options": {}}
    ctx = GraphContext(tools=tools, matching_batch_size=batch_size)
    out: dict[str, Any] = await graph.ainvoke(state, config, context=ctx)
    return out


def _assessment_prompts(script: Script) -> list[str]:
    return [str(m[-1].content) for kind, m in script.seen if kind == "MatchAssessment"]


async def test_batches_run_in_parallel_and_merge_like_one_call(fakes: dict[str, FakeChatModel]) -> None:
    script = Script()
    fakes["primary"].responder = script
    tools = FakeTools()
    one = (await _match(tools, 0, "one"))["match"]
    assert len(_assessment_prompts(script)) == 1

    script.seen.clear()
    split = (await _match(tools, 2, "two"))["match"]
    prompts = _assessment_prompts(script)
    assert len(prompts) == 2  # four requirements, batches of two
    names = ["Python", "LangGraph", "Rust", "PostgreSQL"]
    for prompt, own in zip(prompts, (names[:2], names[2:]), strict=True):
        block = re.search(r"<requirements>(.*?)</requirements>", prompt, re.S)
        assert block is not None
        listed = re.findall(r"^\d+\. (\w+)", block.group(1), re.M)
        assert sorted(listed) == sorted(own)  # each batch sees only its own requirements

    assert [r.requirement for r in split.requirements] == [r.requirement for r in one.requirements]
    assert [(r.status, r.score, r.evidence_chunk_ids) for r in split.requirements] == [
        (r.status, r.score, r.evidence_chunk_ids) for r in one.requirements
    ]
    assert split.overall_score == one.overall_score
