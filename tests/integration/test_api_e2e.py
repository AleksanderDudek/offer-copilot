"""End to end over HTTP: real Postgres, real MCP servers (stdio), fake LLM.

start run → SSE events (nodes, tools, LLM calls with cost) → awaiting approval → approve with edits →
done → application in the tracker; plus resume conflict, CV download, health, config errors, retry.
"""

import json
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT, Settings
from app.main import Overrides, create_app
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.graph_fakes import Script

OFFER = (
    "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. "
    "B2B, remote, salary 25-30k PLN. We offer interesting work. "
) * 6


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in text.split("\n\n"):
        etype = next((ln[7:] for ln in block.splitlines() if ln.startswith("event: ")), None)
        data = next((ln[6:] for ln in block.splitlines() if ln.startswith("data: ")), None)
        if etype and data:
            out.append((etype, json.loads(data)))
    return out


@pytest.fixture
async def client(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, fakes: dict[str, FakeChatModel]
) -> Any:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, ROOT / "data" / "profile.example", emb)
    await build_graph(clean_db, emb, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    fakes["primary"].responder = Script()
    settings = Settings(
        _env_file=None,
        database_url=migrated_url,
        apply_migrations=False,
        log_json=False,
        log_level="WARNING",
        embeddings_model="hash:256",
        admin_token="s3cret",
    )
    env = {
        "DATABASE_URL": migrated_url,
        "EMBEDDINGS_MODEL": "hash:256",
        "APPLY_MIGRATIONS": "false",
        "LOG_LEVEL": "WARNING",
    }
    app = create_app(settings, Overrides(mcp_env=env))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", timeout=60) as c,
    ):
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
    seqs = [d["seq"] for _, d in events]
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
    }
    changed = trail[0]["details"]
    assert changed == {"from": "draft", "to": "sent", "note_chars": len("sent via JJIT")}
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
