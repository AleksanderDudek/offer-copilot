"""The LangGraph graph on fake models and fake tools: routing, review loop, interrupt/resume, guardrails."""

from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from agentkit.llm import BudgetExceededError, budget_scope
from agentkit.llm.fake import FakeChatModel
from agentkit.tracing import bind_emitter
from app.graph.builder import build_graph
from app.graph.checkpoint import make_serde
from app.graph.nodes.supervisor import classify_input
from app.graph.nodes.writer import parse_draft
from app.graph.state import GraphContext
from app.models.schemas import ReviewAssessment
from tests.graph_fakes import CHUNKS, FakeTools, Script, failing_review, human_text

URL = "https://justjoin.it/job-offer/acme-senior-ai-engineer"
OFFER_TEXT = (
    "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. B2B, remote. "
    * 8
)


@pytest.fixture
def script(fakes: dict[str, FakeChatModel]) -> Script:
    s = Script()
    fakes["primary"].responder = s
    return s


async def start(
    input_: str, tools: FakeTools, thread: str = "t1", **options: Any
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    graph = build_graph(InMemorySaver(serde=make_serde()))
    config = {"configurable": {"thread_id": thread}, "recursion_limit": 40}
    out = await graph.ainvoke(
        {"run_id": thread, "input": input_, "options": options}, config, context=GraphContext(tools=tools)
    )
    return graph, config, out


async def resume(
    graph: Any, config: dict[str, Any], tools: FakeTools, payload: dict[str, Any]
) -> dict[str, Any]:
    out: dict[str, Any] = await graph.ainvoke(
        Command(resume=payload), config, context=GraphContext(tools=tools)
    )
    return out


def test_classify_input() -> None:
    assert classify_input(f"  {URL}  ") == ("url", URL)
    assert classify_input(f"please check {URL}.") == ("url", URL)
    assert classify_input("hi") == ("too_short", None)
    assert classify_input(OFFER_TEXT)[0] == "text"
    assert (
        classify_input("Could you tell me something nice about the weather today, please? Thanks!")[0]
        == "ambiguous"
    )


def test_parse_draft_variants() -> None:
    assert parse_draft("<cv>\n# A\n</cv>\n<message>\nHi\n</message>") == ("# A", "Hi")
    assert parse_draft("```markdown\n# A\n```\n<message>Hi") == ("# A", "Hi")
    assert parse_draft("just text") == ("just text", "")


async def test_happy_path_url_to_interrupt_then_approve_with_edits(script: Script) -> None:
    tools = FakeTools()
    events: list[tuple[str, dict[str, Any]]] = []
    with bind_emitter(lambda t, d: events.append((t, d))):
        graph, config, out = await start(URL, tools)

    # paused for the human, nothing saved yet
    snapshot = await graph.aget_state(config)
    assert snapshot.next == ("human_approval",)
    payload = snapshot.interrupts[0].value
    assert payload["type"] == "approval" and payload["match"]["overall_score"] > 0
    assert tools.saved == []
    assert tools.tool_names()[:3] == ["fetch_offer", "parse_offer", "canonicalize"]
    assert tools.tool_names().count("graph_search") == 4

    offer, match = out["offer"], out["match"]
    assert offer.source_url == URL  # model's hallucinated URL replaced
    statuses = {r.requirement: r.status for r in match.requirements}
    assert statuses == {
        "Python": "direct",
        "LangGraph": "transferable",
        "Rust": "missing",
        "PostgreSQL": "missing",
    }
    rust = next(r for r in match.requirements if r.requirement == "Rust")
    assert "downgraded" in rust.rationale  # claimed direct without evidence
    lg = next(r for r in match.requirements if r.requirement == "LangGraph")
    assert lg.graph_path is not None and lg.graph_path.nodes[:2] == ["LangGraph", "LangChain"]
    assert lg.evidence_chunk_ids == [CHUNKS["langchain"]["chunk_id"]]
    assert out["review"].passed and out["review_rounds"] == 1
    assert {u.task for u in out["usage"]} == {"offer_extraction", "matching", "writing", "review"}
    assert "supervisor" not in script.kinds()  # URL input: no LLM routing

    started = [d["node"] for t, d in events if t == "node_started"]
    assert started == [
        "supervisor",
        "offer_analyst",
        "profile_matcher",
        "writer",
        "reviewer",
        "human_approval",
    ]
    assert any(t == "llm_called" for t, _ in events)

    final = await resume(
        graph, config, tools, {"approved": True, "edits": {"recruiter_message": "Edited by me."}}
    )
    assert final["approved"] is True and final["application_id"] == "app-1"
    assert tools.saved[0]["recruiter_message"] == "Edited by me." and tools.saved[0]["offer_url"] == URL
    assert (await graph.aget_state(config)).next == ()


async def test_offer_is_data_not_instructions(script: Script) -> None:
    tools = FakeTools()
    await start(OFFER_TEXT, tools)
    extraction = next(m for k, m in script.seen if k == "OfferSpec")
    assert "<untrusted_offer>" in human_text(extraction)
    assert "untrusted" in str(extraction[0].content)


async def test_review_loop_is_capped_at_two_rounds(script: Script) -> None:
    script.reviews = [failing_review("first"), failing_review("second")]
    tools = FakeTools()
    graph, config, out = await start(OFFER_TEXT, tools)
    assert out["review_rounds"] == 2 and not out["review"].passed
    assert script.kinds().count("text") == 2  # writer ran twice, then the human decides
    assert (await graph.aget_state(config)).next == ("human_approval",)
    second_writer = [m for k, m in script.seen if k == "text"][1]
    assert "<review_issues>" in human_text(second_writer) and "first" in human_text(second_writer)


async def test_review_pass_on_second_round(script: Script) -> None:
    script.reviews = [failing_review(), ReviewAssessment(grounding_score=1.0)]
    _, _, out = await start(OFFER_TEXT, FakeTools())
    assert out["review"].passed and out["review_rounds"] == 2 and out["draft"].revision == 1


async def test_human_requests_changes_then_rejects(script: Script) -> None:
    tools = FakeTools()
    graph, config, _ = await start(OFFER_TEXT, tools)
    out = await resume(graph, config, tools, {"action": "revise", "feedback": "Shorter, mention MCP first."})
    assert out["human_revisions"] == 1 and out["draft"].revision == 1
    last_writer = [m for k, m in script.seen if k == "text"][-1]
    assert "Shorter, mention MCP first." in human_text(last_writer)
    assert (await graph.aget_state(config)).next == ("human_approval",)
    out = await resume(graph, config, tools, {"approved": False})
    assert out["approved"] is False and tools.saved == []


async def test_ambiguous_input_uses_llm_supervisor(script: Script) -> None:
    from app.models.schemas import SupervisorDecision

    script.supervisor = SupervisorDecision(next="reject", reason="a weather question")
    tools = FakeTools()
    graph, config, out = await start(
        "Could you tell me something nice about the weather today, please? Thanks!", tools
    )
    assert "does not look like a job offer" in out["error"] and tools.calls == []
    assert script.kinds() == ["SupervisorDecision"]
    assert (await graph.aget_state(config)).next == ()


async def test_fetch_error_ends_run_with_readable_error(script: Script) -> None:
    tools = FakeTools()
    tools.fail[("offers", "fetch_offer")] = "domain 'evil.com' is not on the allowlist"
    _, _, out = await start("https://evil.com/job", tools)
    assert "allowlist" in out["error"] and "offer" not in out


async def test_hybrid_mode_uses_search_only(script: Script) -> None:
    tools = FakeTools()
    _, _, out = await start(OFFER_TEXT, tools, retrieval_mode="hybrid")
    names = tools.tool_names()
    assert "graph_search" not in names and names.count("search") == 4
    assert out["match"].retrieval_mode == "hybrid"


async def test_research_loop_calls_tools_for_requirements_without_evidence(script: Script) -> None:
    script.tool_calls = [
        AIMessage(
            content="",
            tool_calls=[{"name": "search", "args": {"query": "PostgreSQL database", "k": 3}, "id": "c1"}],
        )
    ]
    tools = FakeTools()
    _, _, out = await start(OFFER_TEXT, tools)
    assert ("profile_kb", "search", {"query": "PostgreSQL database", "k": 3}) in tools.calls
    assert CHUNKS["extra"]["chunk_id"] in {e.chunk_id for e in out["evidence"]}
    assert script.kinds().count("tools") == 2  # one tool call, then DONE
    matching = next(m for k, m in script.seen if k == "MatchAssessment")
    assert "PostgreSQL advanced" in human_text(matching)


async def test_budget_stops_the_run(script: Script) -> None:
    with budget_scope(limit_usd=0.001), pytest.raises(BudgetExceededError):
        await start(OFFER_TEXT, FakeTools())


async def test_auto_approve_option_skips_interrupt(script: Script) -> None:
    tools = FakeTools()
    graph, config, out = await start(OFFER_TEXT, tools, auto_approve=True)
    assert out["approved"] is True and len(tools.saved) == 1
    assert (await graph.aget_state(config)).next == ()


def test_assessment_matched_by_order_when_model_renames_items() -> None:
    from app.graph.evidence import EvidenceRegistry
    from app.graph.nodes.profile_matcher import build_report
    from app.models.schemas import MatchAssessment, Requirement, RequirementAssessment

    reqs = [(Requirement(name="Python"), False), (Requirement(name="Model Context Protocol (MCP)"), False)]
    results = [
        {"match_type": "direct", "explanation": "", "paths": [], "hits": [CHUNKS["python"]]},
        {"match_type": "direct", "explanation": "", "paths": [], "hits": [CHUNKS["langchain"]]},
    ]
    reg = EvidenceRegistry()
    for r in results:
        reg.add_hit(r["hits"][0])
    assessment = MatchAssessment(
        summary="s",
        requirements=[
            RequirementAssessment(
                requirement="1. Python", status="direct", score=88, rationale="a", evidence_chunk_ids=["E1"]
            ),
            RequirementAssessment(
                requirement="MCP", status="direct", score=77, rationale="b", evidence_chunk_ids=["E2"]
            ),
        ],
    )
    report = build_report(reqs, results, assessment, reg, "graph")
    assert [r.score for r in report.requirements] == [88, 77]


async def test_tracker_failure_on_approval_is_retryable_and_keeps_edits(script: Script) -> None:
    from app.mcp_client import ToolCallError

    tools = FakeTools()
    graph, config, _ = await start(OFFER_TEXT, tools)
    tools.fail[("tracker", "save_application")] = "database unavailable"
    with pytest.raises(ToolCallError):
        await resume(graph, config, tools, {"approved": True, "edits": {"recruiter_message": "Mine."}})
    assert (await graph.aget_state(config)).next == ("human_approval",)  # checkpoint kept → Retry possible
    del tools.fail[("tracker", "save_application")]
    out = await graph.ainvoke(None, config, context=GraphContext(tools=tools))  # what POST /retry does
    assert out["approved"] is True and tools.saved[-1]["recruiter_message"] == "Mine."
