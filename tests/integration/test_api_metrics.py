"""specs/008 AC1–AC5 over HTTP: quick check (triage), run estimates, metrics summary with SLOs and alerts."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.fake import FakeChatModel
from app.main import Overrides
from tests.api_harness import api_settings, parse_sse, serve
from tests.graph_fakes import FakeTools, Script

URL = "https://justjoin.it/job-offer/acme-senior-ai-engineer"


@pytest.fixture
async def client(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, fakes: dict[str, FakeChatModel]
) -> AsyncIterator[httpx.AsyncClient]:
    fakes["primary"].responder = Script()
    async with serve(api_settings(migrated_url, tmp_path), Overrides(tools=FakeTools())) as c:
        yield c


async def run_to_rest(client: httpx.AsyncClient, **body: Any) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    run_id = (await client.post("/runs", json={"input": URL, **body})).json()["run_id"]
    return run_id, parse_sse((await client.get(f"/runs/{run_id}/events")).text)


async def test_quick_check_then_draft(client: httpx.AsyncClient) -> None:
    run_id, events = await run_to_rest(client, mode="quick")
    assert events[-1][0] == "awaiting_triage"
    triage = events[-1][1]
    assert triage["match"]["overall_score"] > 0 and triage["actions"] == ["draft", "stop"]
    assert {d["task"] for t, d in events if t == "llm_called"} == {"offer_extraction", "matching"}
    run = (await client.get(f"/runs/{run_id}")).json()
    assert run["status"] == "awaiting_triage" and run["awaiting"]["type"] == "triage"
    assert (await client.get("/runs")).json()[0]["mode"] == "quick"

    wrong = await client.post(f"/runs/{run_id}/resume", json={"action": "approve"})
    assert wrong.status_code == 409 and "draft" in wrong.json()["detail"]
    assert (await client.post(f"/runs/{run_id}/resume", json={"action": "draft"})).status_code == 202
    after = parse_sse(
        (await client.get(f"/runs/{run_id}/events", params={"after": events[-1][1]["seq"]})).text
    )
    assert after[-1][0] == "awaiting_approval"
    assert {d["task"] for t, d in after if t == "llm_called"} == {"writing", "review"}
    wrong = await client.post(f"/runs/{run_id}/resume", json={"action": "stop"})
    assert wrong.status_code == 409 and "approve" in wrong.json()["detail"]

    trail = (await client.get("/audit", params={"run_id": run_id})).json()
    decisions = [a["details"]["action"] for a in trail if a["action"] == "run.decision"]
    created = next(a for a in trail if a["action"] == "run.created")
    assert decisions == ["draft"] and created["details"]["mode"] == "quick"


async def test_quick_check_then_stop(client: httpx.AsyncClient) -> None:
    run_id, _ = await run_to_rest(client, mode="quick")
    assert (await client.post(f"/runs/{run_id}/resume", json={"action": "stop"})).status_code == 202
    events = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert events[-1] == ("done", events[-1][1]) and events[-1][1]["stopped"] is True
    assert events[-1][1]["approved"] is False
    run = (await client.get(f"/runs/{run_id}")).json()
    assert run["status"] == "stopped" and run["draft"] is None


async def test_estimate_from_priors_then_history(client: httpx.AsyncClient) -> None:
    quick = (await client.post("/runs/estimate", json={"mode": "quick"})).json()
    tasks = ["supervisor", "offer_extraction", "guardrail_check", "matching"]
    assert [t["task"] for t in quick["tasks"]] == tasks
    assert {t["source"] for t in quick["tasks"]} == {"prior"} and quick["based_on_runs"] == 0
    assert quick["tasks"][1]["model"] == "fake:primary" and quick["cost_usd"]["expected"] > 0
    lo, mid, hi = (quick["cost_usd"][k] for k in ("low", "expected", "high"))
    assert lo < mid < hi and quick["duration_s"] > 0 and quick["notes"]
    full = (await client.post("/runs/estimate", json={})).json()
    assert full["mode"] == "full" and full["cost_usd"]["expected"] > quick["cost_usd"]["expected"]
    pricier = await client.post("/runs/estimate", json={"model_overrides": {"writing": "fake:backup"}})
    assert pricier.json()["cost_usd"]["expected"] > full["cost_usd"]["expected"]
    bad = await client.post("/runs/estimate", json={"model_profile": "nope"})
    assert bad.status_code == 422 and "nope" in bad.json()["detail"]
    # the same validation as POST /runs: a model outside the catalog is refused, not counted as free
    for endpoint, body in (("/runs/estimate", {}), ("/runs", {"input": URL})):
        unknown = await client.post(endpoint, json={**body, "model_overrides": {"writing": "openai:nope"}})
        assert unknown.status_code == 422 and "openai:nope" in unknown.json()["detail"], endpoint
    assert full["over_budget"] is False

    for _ in range(3):
        await run_to_rest(client)
    learned = (await client.post("/runs/estimate", json={})).json()
    assert learned["based_on_runs"] == 3
    assert {t["source"] for t in learned["tasks"]} == {"history"}
    never = next(t for t in learned["tasks"] if t["task"] == "guardrail_check")  # no run called it
    assert never["calls"] == 0 and never["cost_usd"] == 0
    assert learned["cost_usd"]["low"] <= learned["cost_usd"]["expected"] <= learned["cost_usd"]["high"]

    for _ in range(3):  # quick runs resting at triage have done their analysis and matching: they count
        assert (await run_to_rest(client, mode="quick"))[1][-1][0] == "awaiting_triage"
    assert (await client.post("/runs/estimate", json={"mode": "quick"})).json()["based_on_runs"] == 3


async def test_estimate_flags_a_run_that_may_exceed_the_budget(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    settings = api_settings(migrated_url, tmp_path, max_cost_per_run_usd=0.0001)
    async with serve(settings, Overrides(tools=FakeTools())) as c:
        est = (await c.post("/runs/estimate", json={})).json()
    assert est["over_budget"] is True and any("MAX_COST_PER_RUN_USD" in n for n in est["notes"])


async def test_metrics_summary(client: httpx.AsyncClient, clean_db: AsyncConnectionPool[Any]) -> None:
    empty = (await client.get("/metrics/summary")).json()
    assert empty["runs"]["total"] == 0 and all(s["met"] is None for s in empty["slo"])
    assert empty["alerts"] == []

    for _ in range(2):
        await run_to_rest(client)
    # a provider that keeps failing over: four fallback answers
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT id FROM runs LIMIT 1")
        row = await cur.fetchone()
        assert row is not None
        for seq in range(1000, 1004):
            await conn.execute(
                "INSERT INTO run_events (run_id, seq, type, data) VALUES (%s, %s, 'llm_called', %s)",
                (
                    row["id"],
                    seq,
                    Jsonb(
                        {
                            "task": "matching",
                            "provider": "fake",
                            "model": "backup",
                            "input_tokens": 10,
                            "output_tokens": 5,
                            "cost_usd": 0.001,
                            "latency_ms": 40,
                            "fallback_index": 1,
                            "ok": True,
                        }
                    ),
                ),
            )

    summary = (await client.get("/metrics/summary", params={"days": 1})).json()
    assert summary["window_days"] == 1
    assert summary["runs"]["total"] == 2 and summary["runs"]["by_status"] == {"awaiting_approval": 2}
    values = summary["values"]
    assert values["cost_per_run_p95_usd"] > 0 and values["time_to_decision_p95_s"] is not None
    assert values["time_to_first_event_p95_s"] is not None and values["run_error_rate"] == 0
    assert 0.2 < values["llm_fallback_rate"] < 1 and values["reviewer_fail_rate"] == 0
    by_key = {(r["task"], r["model"]): r for r in summary["llm"]}
    assert by_key[("writing", "fake:primary")]["calls"] == 2
    assert by_key[("matching", "fake:backup")]["fallback_rate"] == 1.0
    writer = next(n for n in summary["nodes"] if n["node"] == "writer")
    assert writer["budget_ms"] == 90000 and writer["over_budget"] is False
    slo = {s["metric"]: s for s in summary["slo"]}
    assert slo["run_error_rate"]["met"] is True and slo["llm_fallback_rate"]["met"] is False
    assert [a["name"] for a in summary["alerts"]] == ["fallbacks_frequent"]
    assert {"golden", "injection"} <= {e["kind"] for e in summary["evals"]}
    assert (await client.get("/metrics/summary", params={"days": 0})).status_code == 422
