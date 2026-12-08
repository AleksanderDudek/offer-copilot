"""specs/007 AC1–AC3 over HTTP: API keys, local mode (network + Host), rate limits, the principal in audit."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.fake import FakeChatModel
from app.main import Overrides
from tests.api_harness import api_settings, serve
from tests.graph_fakes import FakeTools, Script

ALICE, BOB = "alice-key-0123456789", "bob-key-9876543210ab"
KEYS = f"alice:{ALICE},bob:{BOB}"
REMOTE = ("203.0.113.7", 40000)


@pytest.fixture
def db(clean_db: AsyncConnectionPool[Any]) -> AsyncConnectionPool[Any]:
    return clean_db


async def test_api_keys(
    db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path, fakes: dict[str, FakeChatModel]
) -> None:
    fakes["primary"].responder = Script()  # the run it starts needs no provider key
    settings = api_settings(migrated_url, tmp_path, api_keys=KEYS)
    async with serve(
        settings, Overrides(tools=FakeTools()), client=REMOTE, base_url="http://api.example"
    ) as c:
        for headers in ({}, {"Authorization": "Bearer wrong-key-000000000"}, {"X-API-Key": ALICE[:-1]}):
            r = await c.get("/runs", headers=headers)
            assert r.status_code == 401 and r.json()["detail"], headers
            assert "Bearer" in r.headers.get("www-authenticate", "")
        assert (await c.get("/runs", headers={"Authorization": f"Bearer {ALICE}"})).status_code == 200
        assert (await c.get("/runs", headers={"X-API-Key": BOB})).status_code == 200
        for public in ("/healthz", "/", "/openapi.json", "/docs"):
            assert (await c.get(public)).status_code == 200, public

        r = await c.post(
            "/runs", json={"input": "https://justjoin.it/job-offer/acme-ai"}, headers={"X-API-Key": BOB}
        )
        assert r.status_code == 202
        run_id = r.json()["run_id"]
        audit = (await c.get("/audit", params={"run_id": run_id}, headers={"X-API-Key": BOB})).json()
        created = next(a for a in audit if a["action"] == "run.created")
        assert created["details"]["principal"] == "key:bob"


async def test_local_mode(db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path) -> None:
    settings = api_settings(migrated_url, tmp_path)
    tools = Overrides(tools=FakeTools())
    async with serve(settings, tools) as c:
        assert (await c.get("/runs")).status_code == 200
        rebinding = await c.get("/runs", headers={"Host": "evil.example:8000"})
        assert rebinding.status_code == 403 and "DNS-rebinding" in rebinding.json()["detail"]
    async with serve(settings, Overrides(tools=FakeTools()), client=REMOTE) as c:
        r = await c.get("/runs")
        assert r.status_code == 403 and "API_KEYS" in r.json()["detail"]
        assert (await c.get("/healthz")).status_code == 200


async def test_rate_limits(db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path) -> None:
    settings = api_settings(
        migrated_url, tmp_path, rate_limit_writes_per_minute=2, rate_limit_reads_per_minute=5
    )
    async with serve(settings, Overrides(tools=FakeTools())) as c:
        statuses = [(await c.delete("/runs/nope")).status_code for _ in range(3)]
        assert statuses == [404, 404, 429]
        limited = await c.delete("/runs/nope")
        assert int(limited.headers["retry-after"]) >= 1 and "per minute" in limited.json()["detail"]
        # reads have their own budget
        reads = [(await c.get("/runs")).status_code for _ in range(6)]
        assert reads == [200] * 5 + [429]


async def test_redis_outage_does_not_take_the_api_down(
    db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    settings = api_settings(
        migrated_url, tmp_path, redis_url="redis://127.0.0.1:1/0", rate_limit_writes_per_minute=1
    )
    async with serve(settings, Overrides(tools=FakeTools())) as c:
        assert [(await c.delete("/runs/nope")).status_code for _ in range(3)] == [404, 404, 404]


async def test_cross_site_changes_are_refused_in_local_mode(
    db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    async with serve(api_settings(migrated_url, tmp_path), Overrides(tools=FakeTools())) as c:
        # the attack from the review: a page on the internet posts a "simple" multipart form to 127.0.0.1
        forged = await c.post(
            "/profile/documents",
            params={"replace": "true"},
            files={"file": ("cv.md", b"# Invented experience\n")},
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert forged.status_code == 403 and "cross-site" in forged.json()["detail"]
        assert not (tmp_path / "profile" / "cv.md").exists()
        own = await c.delete("/runs/nope", headers={"Origin": "http://localhost:8000"})
        assert own.status_code == 404


async def test_failed_attempts_are_limited_per_address(
    db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    from tests.api_harness import ADMIN, ADMIN_TOKEN

    settings = api_settings(migrated_url, tmp_path, api_keys=KEYS)
    async with serve(
        settings, Overrides(tools=FakeTools()), client=REMOTE, base_url="http://api.example"
    ) as c:
        for _ in range(20):
            assert (await c.get("/runs", headers={"X-API-Key": "wrong-key-0000000000"})).status_code == 401
        blocked = await c.get("/runs", headers={"X-API-Key": ALICE})  # right key, but only after the limit
        assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60"

        for _ in range(5):
            assert (
                await c.post("/admin/retention", headers={"Authorization": "Bearer nope"})
            ).status_code == 401
        assert (await c.post("/admin/retention", headers=ADMIN)).status_code == 429
        assert ADMIN_TOKEN not in str(c.app.state.limiter._counts)  # type: ignore[attr-defined]


async def test_request_bodies_are_capped_before_authentication(
    db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    settings = api_settings(migrated_url, tmp_path, api_keys=KEYS)
    async with serve(
        settings, Overrides(tools=FakeTools()), client=REMOTE, base_url="http://api.example"
    ) as c:
        big = b'{"input": "' + b"x" * 1_100_000 + b'"}'
        declared = await c.post("/runs", content=big, headers={"Content-Type": "application/json"})
        assert declared.status_code == 413  # no key: refused from Content-Length alone

        async def stream() -> Any:
            for _ in range(20):
                yield b"x" * 100_000

        chunked = await c.post("/runs", content=stream(), headers={"Content-Type": "application/json"})
        assert chunked.status_code == 413  # counted while it arrives
        smuggled = await c.post(
            "/uploads",
            content=b"--x\r\n",
            headers={
                "Content-Type": "multipart/form-data; boundary=x",
                "Content-Length": "5",
                "Transfer-Encoding": "chunked",
            },
        )
        assert smuggled.status_code == 411
