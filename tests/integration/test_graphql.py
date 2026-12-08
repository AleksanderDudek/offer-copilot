"""specs/010: GraphQL over the same services and access rules as REST — contract with REST (AC1), DataLoaders
(AC2), mutations and error codes (AC3), subscriptions (AC4), access (AC5) and query limits (AC6)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT
from app.graphql import loaders
from app.main import Overrides, create_app
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.api_harness import api_settings, parse_sse, serve
from tests.graph_fakes import GOOD_DRAFT, FakeTools, Script

OFFER = (
    "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. "
    "B2B, remote, salary 25-30k PLN. We offer interesting work. "
) * 6
ALICE = "alice-key-0123456789"
REMOTE = ("203.0.113.7", 40000)

RUN_QUERY = """
query ($id: ID!) {
  run(id: $id) {
    status mode input
    offer { title company requiredSkills { name } }
    match {
      overallScore counts
      requirements { requirement status score evidenceChunkIds evidence { chunkId text } path { nodes rendered } }
    }
    draft { cvMarkdown recruiterMessage revision messageWords }
    usage { total { calls costUsd } }
    awaiting
  }
}"""


@pytest.fixture
async def client(
    tmp_path: Path,
    clean_db: AsyncConnectionPool[Any],
    migrated_url: str,
    fakes: dict[str, FakeChatModel],
) -> Any:
    """The real app: Postgres, MCP servers over stdio, fake LLM, a local caller."""
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, ROOT / "data" / "profile.example", emb)
    await build_graph(clean_db, emb, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    fakes["primary"].responder = Script()
    async with serve(api_settings(migrated_url, tmp_path)) as c:
        yield c


async def gql(c: httpx.AsyncClient, query: str, variables: dict[str, Any] | None = None, **kw: Any) -> Any:
    r = await c.post("/graphql", json={"query": query, "variables": variables or {}}, **kw)
    assert r.status_code == 200, r.text
    return r.json()


def codes(body: dict[str, Any]) -> list[str | None]:
    return [e.get("extensions", {}).get("code") for e in body.get("errors", [])]


async def paused_run(c: httpx.AsyncClient) -> str:
    run_id: str = (await c.post("/runs", json={"input": OFFER})).json()["run_id"]
    events = parse_sse((await c.get(f"/runs/{run_id}/events")).text)
    assert events[-1][0] == "awaiting_approval"
    return run_id


async def test_graphql_equals_rest_and_drives_a_run(client: httpx.AsyncClient) -> None:
    run_id = await paused_run(client)
    rest = (await client.get(f"/runs/{run_id}")).json()
    body = await gql(client, RUN_QUERY, {"id": run_id})
    assert "errors" not in body
    run = body["data"]["run"]

    # AC1: every value is the REST value (contract over the same run)
    assert (run["status"], run["mode"], run["input"]) == (rest["status"], rest["mode"], rest["input"])
    assert run["offer"]["title"] == rest["offer"]["title"]
    assert [s["name"] for s in run["offer"]["requiredSkills"]] == [
        s["name"] for s in rest["offer"]["required_skills"]
    ]
    assert run["match"]["overallScore"] == rest["match"]["overall_score"]
    assert run["match"]["counts"] == rest["match"]["counts"]
    evidence = {e["chunk_id"]: e["text"] for e in rest["evidence"]}
    for g, r in zip(run["match"]["requirements"], rest["match"]["requirements"], strict=True):
        assert (g["requirement"], g["status"], g["score"]) == (r["requirement"], r["status"], r["score"])
        assert g["evidenceChunkIds"] == r["evidence_chunk_ids"]
        assert [(e["chunkId"], e["text"]) for e in g["evidence"]] == [
            (cid, evidence[cid]) for cid in r["evidence_chunk_ids"] if cid in evidence
        ]
        assert (g["path"] or {}).get("nodes") == (r["graph_path"] or {}).get("nodes")
    langgraph = next(g for g in run["match"]["requirements"] if g["requirement"] == "LangGraph")
    assert "LangChain" in langgraph["path"]["rendered"]
    assert run["draft"]["cvMarkdown"] == rest["draft"]["cv_markdown"]
    assert run["draft"]["messageWords"] == rest["draft"]["message_words"]
    assert run["usage"]["total"]["costUsd"] == pytest.approx(rest["usage"]["total"]["cost_usd"])
    assert run["awaiting"] == rest["awaiting"]

    unknown = await gql(client, RUN_QUERY, {"id": "nope"})
    assert unknown == {"data": {"run": None}}

    # AC3: errors carry a code and the REST sentence, no stack trace
    resume = """mutation ($id: ID!, $action: String!, $edits: DraftEdits) {
      resumeRun(id: $id, action: $action, edits: $edits) { runId status } }"""
    wrong = await gql(client, resume, {"id": run_id, "action": "draft"})
    assert codes(wrong) == ["CONFLICT"] and "waiting for approval" in wrong["errors"][0]["message"]
    assert "traceback" not in str(wrong).lower()
    missing = await gql(client, resume, {"id": "nope", "action": "approve"})
    assert codes(missing) == ["NOT_FOUND"]
    bad = await gql(client, resume, {"id": run_id, "action": "maybe"})
    assert codes(bad) == ["INVALID_INPUT"] and "action" in bad["errors"][0]["message"]

    ok = await gql(
        client, resume, {"id": run_id, "action": "approve", "edits": {"recruiterMessage": "My own words."}}
    )
    assert ok["data"]["resumeRun"] == {"runId": run_id, "status": "running"}
    after = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert after[-1][0] == "done"

    # AC2: applications with their run; the tracker entry is the one REST shows
    apps = await gql(client, "{ applications { id status recruiterMessage run { runId status } } }")
    (app,) = apps["data"]["applications"]
    assert app["recruiterMessage"] == "My own words." and app["run"] == {"runId": run_id, "status": "done"}
    assert (await gql(client, '{ applications(status: "sent") { id } }'))["data"]["applications"] == []
    assert codes(await gql(client, '{ applications(status: "won") { id } }')) == ["INVALID_INPUT"]

    update = """mutation ($id: ID!, $status: String!) {
      updateApplicationStatus(id: $id, status: $status, note: "sent via JJIT") { status statusHistory } }"""
    moved = await gql(client, update, {"id": app["id"], "status": "sent"})
    assert moved["data"]["updateApplicationStatus"]["status"] == "sent"
    assert codes(await gql(client, update, {"id": "999999", "status": "sent"})) == ["NOT_FOUND"]
    assert codes(await gql(client, update, {"id": app["id"], "status": "won"})) == ["INVALID_INPUT"]

    # same audit rows as REST, with the caller
    trail = (await client.get("/audit", params={"run_id": run_id})).json()
    decision = next(a for a in trail if a["action"] == "run.decision")
    assert decision["details"]["principal"] == "local" and decision["details"]["edited_fields"] == [
        "recruiter_message"
    ]
    changed = next(a for a in trail if a["action"] == "application.status_changed")
    assert changed["details"]["principal"] == "local"


async def test_start_run_validation_and_masking(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = """mutation ($input: StartRunInput!) { startRun(input: $input) { runId status } }"""
    both = await gql(client, start, {"input": {"input": OFFER, "fileRef": "abc"}})
    assert codes(both) == ["INVALID_INPUT"] and "exactly one of" in both["errors"][0]["message"]
    rest = await client.post("/runs", json={"input": OFFER, "file_ref": "abc"})
    assert rest.status_code == 422 and "exactly one of" in str(rest.json())  # the same rule, the same words
    profile = await gql(client, start, {"input": {"input": OFFER, "modelProfile": "nope"}})
    assert codes(profile) == ["CONFIG_ERROR"] and "model configuration" in profile["errors"][0]["message"]
    started = await gql(client, start, {"input": {"input": OFFER, "mode": "quick"}})
    run_id = started["data"]["startRun"]["runId"]
    listing = (await client.get("/runs")).json()
    assert listing[0]["run_id"] == run_id and listing[0]["mode"] == "quick"

    async def broken(limit: int = 30) -> list[dict[str, Any]]:
        raise RuntimeError("password=hunter2 in a stack trace")

    monkeypatch.setattr(client.app.state.runs, "list", broken)  # type: ignore[attr-defined]
    masked = await gql(client, "{ runs { runId } }")
    assert masked["errors"][0]["message"] == "Unexpected error." and "hunter2" not in str(masked)


async def test_run_details_load_in_one_batch(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [await paused_run(client), await paused_run(client)]
    batches: list[list[str]] = []
    real = loaders.run_details

    async def counting(runs: Any, run_ids: list[str], *args: Any) -> list[Any]:
        batches.append(list(run_ids))
        return await real(runs, run_ids, *args)

    monkeypatch.setattr(loaders, "run_details", counting)
    limiter = client.app.state.limiter  # type: ignore[attr-defined]
    before = await limiter.count("read:local")
    body = await gql(
        client, "{ runs(limit: 5) { runId status detail { status match { overallScore } offer { title } } } }"
    )
    # one read for the request and one for each 10 run details it loads (REST: one per GET /runs/{id})
    assert await limiter.count("read:local") - before == 2
    rows = body["data"]["runs"]
    assert {r["runId"] for r in rows} == set(ids)
    assert all(r["detail"]["match"]["overallScore"] >= 0 and r["detail"]["offer"]["title"] for r in rows)
    assert len(batches) == 1 and sorted(batches[0]) == sorted(ids)  # one load for every run of the query
    assert codes(await gql(client, "{ runs(limit: 0) { runId } }")) == ["INVALID_INPUT"]
    # application → run goes through the summary loader: one query for every entry
    summaries: list[list[str]] = []
    real_summaries = loaders.run_summaries

    async def counting_summaries(runs: Any, run_ids: list[str]) -> list[Any]:
        summaries.append(list(run_ids))
        return await real_summaries(runs, run_ids)

    monkeypatch.setattr(loaders, "run_summaries", counting_summaries)
    await client.post(f"/runs/{ids[0]}/resume", json={"action": "approve"})
    assert parse_sse((await client.get(f"/runs/{ids[0]}/events")).text)[-1][0] == "done"
    service = client.app.state.applications  # type: ignore[attr-defined]
    (row,) = await service.list(None, 10)  # the same offer twice is one tracker entry: add a second by hand

    async def two(status: Any = None, limit: int = 200) -> list[dict[str, Any]]:
        return [row, {**row, "id": "2", "run_id": ids[1]}]

    monkeypatch.setattr(service, "list", two)
    apps = await gql(client, "{ applications { id run { runId } } }")
    assert {a["run"]["runId"] for a in apps["data"]["applications"]} == set(ids)
    assert len(summaries) == 1 and sorted(summaries[0]) == sorted(ids)


async def test_one_failing_run_fails_only_its_own_detail(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    good, bad = await paused_run(client), await paused_run(client)
    runs = client.app.state.runs  # type: ignore[attr-defined]
    real_get = runs.get

    async def flaky(run_id: str) -> dict[str, Any]:
        if run_id == bad:
            raise RuntimeError("checkpoint could not be read")
        return dict(await real_get(run_id))

    monkeypatch.setattr(runs, "get", flaky)
    body = (await client.post("/graphql", json={"query": "{ runs { runId detail { status } } }"})).json()
    by_id = {r["runId"]: r["detail"] for r in body["data"]["runs"]}
    assert by_id[good] == {"status": "awaiting_approval"} and by_id[bad] is None
    assert [e["message"] for e in body["errors"]] == ["Unexpected error."]


async def test_caller_mistakes_stay_readable_and_out_of_the_log(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    """A variable of the wrong type is the caller's mistake: answered as is, never logged (it may be offer text)."""
    start = "mutation ($input: StartRunInput!) { startRun(input: $input) { runId } }"
    secret = "Anna Nowak, anna.nowak@example.com, +48 600 100 200"
    body = await gql(client, start, {"input": {"input": [secret]}})
    assert body.get("data") is None and "Unexpected error." not in str(body)
    assert "String" in body["errors"][0]["message"]
    assert secret.split(",")[1].strip() not in caplog.text
    # subscriptions need the WebSocket; queries over GET are refused (a page could send them cross-site)
    sub = await client.post("/graphql", json={"query": 'subscription { runEvents(id: "x") { seq } }'})
    assert sub.status_code == 400 and "subscriptions are not allowed" in sub.text
    get = await client.get("/graphql", params={"query": "{ runs { runId } }"})
    assert get.status_code == 400 and "not allowed when using GET" in get.text
    assert "anna.nowak" not in caplog.text


async def test_access_and_limits(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, fakes: dict[str, FakeChatModel]
) -> None:
    fakes["primary"].responder = Script()
    settings = api_settings(migrated_url, tmp_path, api_keys=f"alice:{ALICE}", rate_limit_writes_per_minute=1)
    key = {"Authorization": f"Bearer {ALICE}"}
    async with serve(
        settings, Overrides(tools=FakeTools()), client=REMOTE, base_url="http://api.example"
    ) as c:
        # AC5: no key, no answer; queries need a key
        r = await c.post("/graphql", json={"query": "{ runs { runId } }"})
        assert r.status_code == 401 and "Bearer" in r.headers["www-authenticate"]
        assert (await gql(c, "{ runs { runId } }", headers=key))["data"] == {"runs": []}
        # each mutation spends the write budget (1 per minute here): the second is refused, with a code
        two = """mutation { a: startRun(input: {input: "%s"}) { runId } b: startRun(input: {input: "%s"}) { runId } }"""
        body = await gql(c, two % (OFFER[:200], OFFER[:200]), headers=key)
        assert body["data"]["a"]["runId"] and body["data"]["b"] is None and codes(body) == ["RATE_LIMITED"]
        audit = (await c.get("/audit", params={"run_id": body["data"]["a"]["runId"]}, headers=key)).json()
        assert next(a for a in audit if a["action"] == "run.created")["details"]["principal"] == "key:alice"
        # GraphiQL only in local mode
        ide = await c.get("/graphql", headers={**key, "Accept": "text/html"})
        assert ide.status_code != 200 or "graphiql" not in ide.text.lower()

        # AC6: limits reject before any resolver runs
        calls: list[int] = []
        real_list = c.app.state.runs.list  # type: ignore[attr-defined]

        async def counted(limit: int = 30) -> list[dict[str, Any]]:
            calls.append(limit)
            return await real_list(limit)

        c.app.state.runs.list = counted  # type: ignore[attr-defined]
        aliases = "{ " + " ".join(f"a{i}: runs {{ runId }}" for i in range(16)) + " }"
        tokens = "{ runs { " + " ".join(["runId"] * 2100) + " } }"
        for query in (aliases, tokens):
            rejected = await gql(c, query, headers=key)
            assert rejected.get("data") is None and rejected["errors"], query[:40]
        assert calls == []
        get_mutation = await c.get(
            "/graphql", params={"query": 'mutation { startRun(input: {input: "x"}) { runId } }'}, headers=key
        )
        assert get_mutation.status_code == 400 and "not allowed when using GET" in get_mutation.text

    local = api_settings(migrated_url, tmp_path, graphql_introspection=False)
    async with serve(local, Overrides(tools=FakeTools())) as c:
        forged = await c.post(
            "/graphql",
            json={"query": 'mutation { startRun(input: {input: "x"}) { runId } }'},
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert forged.status_code == 403
        intro = await gql(c, "{ __schema { queryType { name } } }")
        assert intro.get("data") is None and "introspection" in str(intro["errors"]).lower()
        ide = await c.get("/graphql", headers={"Accept": "text/html"})
        assert ide.status_code == 200 and "graphiql" in ide.text.lower()
        # no page of the app can be framed by another site (GraphiQL with a mutation filled in)
        assert ide.headers["x-frame-options"] == "DENY"
        assert ide.headers["content-security-policy"] == "frame-ancestors 'none'"
        assert ide.headers["x-content-type-options"] == "nosniff"


def _init(ws: Any, payload: dict[str, Any] | None = None) -> None:
    ws.send_json({"type": "connection_init", "payload": payload or {}})


async def test_subscription_follows_a_run(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, fakes: dict[str, FakeChatModel]
) -> None:
    """AC4 + AC5 over graphql-transport-ws (API-key mode: the test client's address is not local)."""
    script = Script()
    gate = threading.Event()  # the writer waits until the subscription listens, so live deltas are seen
    script.drafts.append(lambda messages: (gate.wait(10), GOOD_DRAFT)[1])
    fakes["primary"].responder = script
    settings = api_settings(migrated_url, tmp_path, api_keys=f"alice:{ALICE}")
    app = create_app(settings, Overrides(tools=FakeTools()))
    proto = ["graphql-transport-ws"]
    with TestClient(app) as tc:
        # no key, a wrong key: the connection is refused at connection_init
        for payload in ({}, {"Authorization": "Bearer wrong-key-0000000000"}):
            with tc.websocket_connect("/graphql", subprotocols=proto) as ws:
                _init(ws, payload)
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_json()
                assert closed.value.code == 4403

        run_id = tc.post("/runs", json={"input": OFFER}, headers={"X-API-Key": ALICE}).json()["run_id"]
        runs = app.state.runs
        with tc.websocket_connect("/graphql", subprotocols=proto) as ws:
            _init(ws, {"Authorization": f"Bearer {ALICE}"})  # browsers cannot set headers: key in the payload
            assert ws.receive_json()["type"] == "connection_ack"
            ws.send_json(
                {
                    "id": "1",
                    "type": "subscribe",
                    "payload": {
                        "query": "subscription ($id: ID!) { runEvents(id: $id) { seq type ts data } }",
                        "variables": {"id": run_id},
                    },
                }
            )
            for _ in range(200):
                live = runs._live.get(run_id)
                if live and live.subscribers:
                    break
                time.sleep(0.05)  # noqa: ASYNC251 - the app runs in the test client's own thread
            gate.set()
            events, done = [], False
            while not done:
                msg = ws.receive_json()
                if msg["type"] == "next":
                    assert "errors" not in msg["payload"], msg
                    events.append(msg["payload"]["data"]["runEvents"])
                done = msg["type"] == "complete"
        stored = [e for e in events if e["seq"] is not None]
        deltas = [e for e in events if e["type"] == "draft_delta"]
        assert stored[-1]["type"] == "awaiting_approval"  # completes when the run comes to rest
        assert [e["seq"] for e in stored] == sorted(e["seq"] for e in stored)
        assert deltas and all(e["seq"] is None for e in deltas)
        assert "".join(e["data"]["text"] for e in deltas) == GOOD_DRAFT

        # the same events as SSE (stored ones)
        sse = parse_sse(tc.get(f"/runs/{run_id}/events", headers={"X-API-Key": ALICE}).text)
        assert [(d["seq"], t) for t, d in sse] == [(e["seq"], e["type"]) for e in stored]

        with tc.websocket_connect("/graphql", subprotocols=proto, headers={"X-API-Key": ALICE}) as ws:
            _init(ws)  # a key in the handshake headers works too
            assert ws.receive_json()["type"] == "connection_ack"
            ws.send_json(
                {
                    "id": "2",
                    "type": "subscribe",
                    "payload": {"query": 'subscription { runEvents(id: "nope") { seq } }'},
                }
            )
            msg = ws.receive_json()
            assert msg["type"] in ("error", "next")
            assert "NOT_FOUND" in str(msg) or "run not found" in str(msg)


def _until_done(ws: Any, op_id: str) -> list[dict[str, Any]]:
    """Messages of one operation until it completes or fails."""
    out: list[dict[str, Any]] = []
    while True:
        msg = ws.receive_json()
        if msg.get("id") != op_id:
            continue
        out.append(msg)
        if msg["type"] in ("complete", "error"):
            return out


async def test_websocket_runs_subscriptions_only_each_one_read(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, fakes: dict[str, FakeChatModel]
) -> None:
    """A WebSocket context outlives its operations: queries there would escape the read limit and keep loader
    caches for the connection's lifetime, so the socket runs subscriptions only, each charged one read."""
    fakes["primary"].responder = Script()
    settings = api_settings(migrated_url, tmp_path, api_keys=f"alice:{ALICE}", rate_limit_reads_per_minute=3)
    app = create_app(settings, Overrides(tools=FakeTools()))
    proto = ["graphql-transport-ws"]
    sub = {"query": 'subscription { runEvents(id: "nope") { seq } }'}
    with TestClient(app) as tc, tc.websocket_connect("/graphql", subprotocols=proto) as ws:
        _init(ws, {"X-API-Key": ALICE})  # read 1 of 3
        assert ws.receive_json()["type"] == "connection_ack"
        ws.send_json({"id": "q", "type": "subscribe", "payload": {"query": "{ runs(limit: 200) { runId } }"}})
        (refused,) = _until_done(ws, "q")
        assert refused["type"] == "error" and "queries are not allowed" in str(refused)
        ws.send_json(
            {
                "id": "m",
                "type": "subscribe",
                "payload": {"query": 'mutation { resumeRun(id: "x", action: "stop") { runId } }'},
            }
        )
        assert "mutations are not allowed" in str(_until_done(ws, "m"))
        outcomes = []
        for i in range(3):
            ws.send_json({"id": f"s{i}", "type": "subscribe", "payload": sub})
            outcomes.append(str(_until_done(ws, f"s{i}")))
        assert ["NOT_FOUND" in o for o in outcomes] == [True, True, False]  # reads 2 and 3
        assert "RATE_LIMITED" in outcomes[2]


async def test_cross_site_websocket_is_refused_at_the_handshake(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    app = create_app(api_settings(migrated_url, tmp_path), Overrides(tools=FakeTools()))
    with (
        TestClient(app) as tc,
        pytest.raises(WebSocketDisconnect) as closed,
        tc.websocket_connect(
            "/graphql", subprotocols=["graphql-transport-ws"], headers={"Origin": "https://evil.example"}
        ) as ws,
    ):
        _init(ws)
        ws.receive_json()
    assert closed.value.code == 1008  # policy violation, before connection_init is read


async def test_depth_limit_rejects_before_resolving() -> None:
    from app.graphql.schema import build_schema

    deep = "{ applications { run { detail { match { requirements { path { nodes } } } } } } }"  # 7 levels
    result = await build_schema(max_depth=5).execute(deep)  # the limiter counts this as 6
    assert result.errors and "exceeds maximum operation depth" in result.errors[0].message
    assert result.data is None  # no resolver ran (it would have needed a context)
