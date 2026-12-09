"""End to end over HTTP: real Postgres, real MCP servers (stdio), fake LLM.

start run → SSE events (nodes, tools, LLM calls with cost) → awaiting approval → approve with edits →
done → application in the tracker; plus resume conflict, CV download, health, config errors, retry.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT
from app.main import Overrides
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.api_harness import api_settings, parse_sse, serve
from tests.graph_fakes import Script

OFFER = (
    "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. "
    "B2B, remote, salary 25-30k PLN. We offer interesting work. "
) * 6


@pytest.fixture
async def client(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    clean_db: AsyncConnectionPool[Any],
    migrated_url: str,
    fakes: dict[str, FakeChatModel],
) -> Any:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, ROOT / "data" / "profile.example", emb)
    await build_graph(clean_db, emb, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    fakes["primary"].responder = Script()
    exporter = getattr(request, "param", None)  # an InMemorySpanExporter for the tracing test
    async with serve(api_settings(migrated_url, tmp_path), Overrides(span_exporter=exporter)) as c:
        yield c


async def test_full_flow_over_http(client: httpx.AsyncClient) -> None:
    r = await client.post("/runs", json={"input": OFFER})
    assert r.status_code == 202
    run_id = r.json()["run_id"]

    events = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    types = [t for t, _ in events]
    assert types[-1] == "awaiting_approval"
    assert {"node_started", "node_finished", "tool_called", "llm_called"} <= set(types)
    llm = [d for t, d in events if t == "llm_called"]
    assert all(d["cost_usd"] > 0 and d["provider"] == "fake" for d in llm)
    assert {d["task"] for d in llm} == {"offer_extraction", "matching", "writing", "review"}
    assert any(d["tool"] == "graph_search" for t, d in events if t == "tool_called")
    seqs = [d["seq"] for t, d in events if t != "draft_delta"]  # draft_delta is live-only: no seq
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)

    run = (await client.get(f"/runs/{run_id}")).json()
    assert run["status"] == "awaiting_approval" and run["next"] == ["human_approval"]
    assert run["draft"]["cv_markdown"] and run["usage"]["total"]["cost_usd"] > 0
    assert {r["requirement"]: r["status"] for r in run["match"]["requirements"]}[
        "LangGraph"
    ] == "transferable"
    assert run["awaiting"]["revisions_left"] == 3

    cv = await client.get(f"/runs/{run_id}/cv.md")
    assert cv.status_code == 200 and "attachment" in cv.headers["content-disposition"]

    r = await client.post(
        f"/runs/{run_id}/resume", json={"approved": True, "edits": {"recruiter_message": "My own words."}}
    )
    assert r.status_code == 202
    after = parse_sse((await client.get(f"/runs/{run_id}/events", params={"after": seqs[-1]})).text)
    done = [d for t, d in after if t == "done"]
    assert done and done[0]["approved"] is True and done[0]["application_id"]

    apps = (await client.get("/applications")).json()
    assert len(apps) == 1 and apps[0]["recruiter_message"] == "My own words." and apps[0]["run_id"] == run_id
    upd = await client.patch(
        f"/applications/{apps[0]['id']}", json={"status": "sent", "note": "sent via JJIT"}
    )
    assert upd.status_code == 200 and upd.json()["status"] == "sent"

    assert (await client.post(f"/runs/{run_id}/resume", json={"approved": True})).status_code == 409
    listing = (await client.get("/runs")).json()
    assert listing[0]["run_id"] == run_id and listing[0]["status"] == "done" and listing[0]["cost_usd"] > 0

    # the whole stream can be replayed later
    replay = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert [t for t, _ in replay][-1] == "done"

    # every human decision and tracker change is in the audit log, without content
    trail = (await client.get("/audit", params={"run_id": run_id})).json()
    assert [(a["actor"], a["action"]) for a in reversed(trail)] == [
        ("user", "run.created"),
        ("user", "run.decision"),
        ("agent", "application.created"),
        ("user", "application.status_changed"),
    ]
    decision = next(a for a in trail if a["action"] == "run.decision")
    assert decision["details"] == {
        "action": "approve",
        "edited_fields": ["recruiter_message"],
        "feedback_chars": 0,
        "principal": "local",  # who decided (local mode: the single local user)
    }
    changed = trail[0]["details"]
    assert changed == {
        "from": "draft",
        "to": "sent",
        "note_chars": len("sent via JJIT"),
        "principal": "local",
    }
    assert "My own words" not in json.dumps(trail)
    only_app = (await client.get("/audit", params={"entity": "application", "limit": 1})).json()
    assert len(only_app) == 1 and only_app[0]["action"] == "application.status_changed"


async def test_revise_then_reject(client: httpx.AsyncClient) -> None:
    run_id = (await client.post("/runs", json={"input": OFFER})).json()["run_id"]
    first = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    r = await client.post(f"/runs/{run_id}/resume", json={"action": "revise", "feedback": "Shorter please."})
    assert r.status_code == 202
    second = parse_sse(
        (await client.get(f"/runs/{run_id}/events", params={"after": first[-1][1]["seq"]})).text
    )
    assert [d["node"] for t, d in second if t == "node_started"][:3] == [
        "human_approval",
        "writer",
        "reviewer",
    ]
    assert second[-1][0] == "awaiting_approval" and second[-1][1]["revisions_left"] == 2
    await client.post(f"/runs/{run_id}/resume", json={"action": "reject"})
    third = parse_sse(
        (await client.get(f"/runs/{run_id}/events", params={"after": second[-1][1]["seq"]})).text
    )
    assert third[-1][0] == "done" and third[-1][1]["approved"] is False
    assert (await client.get(f"/runs/{run_id}")).json()["status"] == "rejected"


async def test_errors_and_health(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = await client.post("/runs", json={"input": OFFER, "model_overrides": {"matching": "nope:model"}})
    assert bad.status_code == 422 and "unknown provider" in bad.json()["detail"]
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    nokey = await client.post(
        "/runs", json={"input": OFFER, "model_overrides": {"writing": "anthropic:claude-sonnet-5-5"}}
    )
    assert nokey.status_code == 422 and "ANTHROPIC_API_KEY not set" in nokey.json()["detail"]
    assert (await client.get("/runs/doesnotexist")).status_code == 404

    run_id = (await client.post("/runs", json={"input": "hi"})).json()["run_id"]
    events = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert events[-1][0] == "error" and "too short" in events[-1][1]["message"]
    assert (await client.post(f"/runs/{run_id}/retry")).status_code == 409  # finished: nothing to retry

    health = (await client.get("/health")).json()
    assert (
        health["database"]["ok"]
        and health["mcp"]["profile_kb"]["ok"]
        and health["knowledge_base"]["entities"] > 0
    )
    assert health["status"] == "ok"
    assert (await client.post("/admin/rebuild-graph")).status_code == 401
    page = await client.get("/")
    assert page.status_code == 200 and "Offer Copilot" in page.text
    assert (await client.get("/static/app.js")).status_code == 200


async def test_a_failed_run_is_retried_from_its_checkpoint_and_audited(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unexpected failure keeps the checkpoint; POST /retry re-runs the step that failed and writes
    ``run.retried`` to the audit log (specs/013 AC7)."""
    import app.graph.nodes.writer as writer_node

    real = writer_node.parse_draft
    failures = iter([RuntimeError("the writer crashed")])

    def flaky(text: str) -> tuple[str, str]:
        if (exc := next(failures, None)) is not None:
            raise exc
        return real(text)

    monkeypatch.setattr(writer_node, "parse_draft", flaky)
    run_id = (await client.post("/runs", json={"input": OFFER})).json()["run_id"]
    events = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert events[-1][0] == "error"
    assert (await client.get(f"/runs/{run_id}")).json()["status"] == "error"

    assert (await client.post(f"/runs/{run_id}/retry")).status_code == 202
    events = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert events[-1][0] == "awaiting_approval"
    trail = (await client.get("/audit", params={"run_id": run_id})).json()
    assert [a["action"] for a in trail] == ["run.retried", "run.created"]
    assert trail[0]["details"]["from_step"] == "writer" and trail[0]["actor"] == "user"


class RecordingScores:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def score(self, name: str, value: Any, **kw: Any) -> str:
        self.calls.append({"name": name, "value": value, **kw})
        return "s"


SPANS = InMemorySpanExporter()


@pytest.mark.parametrize("client", [SPANS], indirect=True)
async def test_run_is_one_trace_per_drive(client: httpx.AsyncClient) -> None:
    exporter = SPANS
    scores = RecordingScores()
    client.app.state.runs.scores = scores  # type: ignore[attr-defined]
    run_id = (await client.post("/runs", json={"input": OFFER})).json()["run_id"]
    first = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    # The pause event goes out while the drive still flushes event writes inside its root span: wait for the
    # drive to end, or the "run" span may not be finished yet (a slow database on CI widens that window).
    await client.app.state.runs._await_idle(run_id)  # type: ignore[attr-defined]
    run = (await client.get(f"/runs/{run_id}")).json()
    trace_id = run["trace_id"]
    assert trace_id and run["trace_url"] is None  # no Langfuse project / URL template configured

    spans = [s for s in exporter.get_finished_spans() if format(s.context.trace_id, "032x") == trace_id]
    names = [s.name for s in spans]
    root = next(s for s in spans if s.parent is None)
    assert root.name == "run" and (root.attributes or {})["langfuse.session.id"] == run_id
    assert {
        "node:supervisor",
        "node:offer_analyst",
        "node:profile_matcher",
        "node:writer",
        "node:reviewer",
    } <= set(names)
    assert any(n.startswith("tool:profile_kb.") for n in names)
    gens = [s for s in spans if (s.attributes or {}).get("langfuse.observation.type") == "generation"]
    assert {(g.attributes or {})["langfuse.observation.metadata.task"] for g in gens} == {
        "offer_extraction",
        "matching",
        "writing",
        "review",
    }
    assert all(d["trace_id"] == trace_id for t, d in first if t == "llm_called")

    await client.post(f"/runs/{run_id}/resume", json={"action": "approve"})
    parse_sse((await client.get(f"/runs/{run_id}/events", params={"after": first[-1][1]["seq"]})).text)
    resumed = (await client.get(f"/runs/{run_id}")).json()["trace_id"]
    assert resumed != trace_id  # the resume is its own trace in the same session
    roots = [s for s in exporter.get_finished_spans() if s.parent is None and s.name.startswith("run")]
    assert {(s.attributes or {})["langfuse.session.id"] for s in roots} == {run_id}
    await asyncio.sleep(0)  # let the background score task run
    await asyncio.gather(*client.app.state.runs._background)  # type: ignore[attr-defined]
    assert [(c["name"], c["value"], c["trace_id"]) for c in scores.calls] == [
        ("human_decision", "approve", trace_id),
        ("approved", 1, trace_id),
    ]


async def test_draft_streams_live(client: httpx.AsyncClient, fakes: dict[str, FakeChatModel]) -> None:
    """specs/009 AC1: draft_delta arrives while the writer writes; live-only (no id, not stored, not replayed)."""
    import threading

    from tests.api_harness import wait_for
    from tests.graph_fakes import GOOD_DRAFT

    script: Script = fakes["primary"].responder
    gate = threading.Event()  # the writer's model waits (in its worker thread) until a listener is attached
    script.drafts.append(lambda messages: (gate.wait(10), GOOD_DRAFT)[1])
    run_id = (await client.post("/runs", json={"input": OFFER})).json()["run_id"]
    reader = asyncio.create_task(client.get(f"/runs/{run_id}/events"))
    runs = client.app.state.runs  # type: ignore[attr-defined]

    async def listening() -> bool:
        live = runs._live.get(run_id)
        return bool(live and live.subscribers)

    await wait_for(listening)
    gate.set()
    raw = (await reader).text
    events = parse_sse(raw)
    deltas = [d for t, d in events if t == "draft_delta"]
    assert deltas and "".join(d["text"] for d in deltas) == GOOD_DRAFT
    assert all(d["node"] == "writer" and d["revision"] == 0 and d["attempt"] == 0 for d in deltas)
    assert all("seq" not in d for d in deltas)
    for block in raw.split("\n\n"):
        if "event: draft_delta" in block:
            assert not any(line.startswith("id:") for line in block.splitlines())
    finished = next(d for t, d in events if t == "node_finished" and d["node"] == "writer")
    assert finished["seq"] > 0  # stored events keep their ids

    replay = parse_sse((await client.get(f"/runs/{run_id}/events?after=0")).text)
    assert "draft_delta" not in {t for t, _ in replay} and replay[-1][0] == "awaiting_approval"
    async with runs.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) AS n FROM run_events WHERE run_id = %s AND type = 'draft_delta'", (run_id,)
        )
        assert (await cur.fetchone())["n"] == 0
