"""specs/014 AC8: `GET /readyz` is the readiness probe the kubelet can call: no credentials, the database answers or
not, and nothing else in the body."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.main import create_app

KUBELET = ("10.244.0.1", 41000)  # the node's address: not local, no key
POD = "http://10.244.0.17:8000"  # the kubelet addresses the pod by IP


class _Conn:
    def __init__(self, fail: BaseException | None, delay: float) -> None:
        self.fail, self.delay = fail, delay
        self.queries = 0

    async def execute(self, sql: str) -> None:
        assert sql == "SELECT 1"
        self.queries += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise self.fail


class _Pool:
    def __init__(self, fail: BaseException | None = None, delay: float = 0.0) -> None:
        self.conn = _Conn(fail, delay)

    @contextlib.asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield self.conn


def _client(pool: Any, **settings: Any) -> httpx.AsyncClient:
    app = create_app(Settings(_env_file=None, **settings))  # type: ignore[call-arg]
    app.state.pool = pool
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=KUBELET), base_url=POD)


@pytest.mark.parametrize("keys", [None, "ops:a-long-enough-probe-test-key"], ids=["local mode", "api keys"])
async def test_ready_when_the_database_answers(keys: str | None) -> None:
    async with _client(_Pool(), api_keys=keys) as c:
        r = await c.get("/readyz")
    assert r.status_code == 200 and r.json() == {"status": "ready"}


async def test_not_ready_without_the_database_and_the_error_stays_inside() -> None:
    async with _client(_Pool(fail=OSError("connection refused to db.internal:5432 user=copilot"))) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503 and r.json() == {"status": "not ready"}


async def test_a_database_that_hangs_is_not_ready_within_the_timeout() -> None:
    async with _client(_Pool(delay=30), readyz_timeout_s=0.05) as c:
        r = await asyncio.wait_for(c.get("/readyz"), timeout=5)
    assert r.status_code == 503


async def test_not_ready_before_the_pool_exists() -> None:
    app = create_app(Settings(_env_file=None))  # type: ignore[call-arg]
    transport = httpx.ASGITransport(app=app, client=KUBELET)
    async with httpx.AsyncClient(transport=transport, base_url=POD) as c:
        r = await c.get("/readyz")
    assert r.status_code == 503


async def test_probes_are_never_rate_limited() -> None:
    async with _client(
        _Pool(), api_keys="ops:a-long-enough-probe-test-key", rate_limit_reads_per_minute=1
    ) as c:
        statuses = {(await c.get("/readyz")).status_code for _ in range(5)}
    assert statuses == {200}


async def test_concurrent_probes_share_one_database_query() -> None:
    """No key is needed, so without this anyone could turn requests into database connections."""
    pool = _Pool(delay=0.05)
    async with _client(pool) as c:
        responses = await asyncio.gather(*(c.get("/readyz") for _ in range(20)))
    assert {r.status_code for r in responses} == {200}
    assert pool.conn.queries == 1


async def test_the_answer_is_reused_for_a_moment_then_checked_again() -> None:
    pool = _Pool()
    async with _client(pool, readyz_cache_s=10) as c:
        for _ in range(3):
            assert (await c.get("/readyz")).status_code == 200
    assert pool.conn.queries == 1

    pool = _Pool()
    async with _client(pool, readyz_cache_s=0) as c:
        for _ in range(3):
            assert (await c.get("/readyz")).status_code == 200
    assert pool.conn.queries == 3


async def test_probes_that_waited_share_the_query_even_without_a_cache() -> None:
    """READYZ_CACHE_S=0 must not turn N waiting probes into N queries, one after the other."""
    pool = _Pool(delay=0.05)
    async with _client(pool, readyz_cache_s=0) as c:
        responses = await asyncio.gather(*(c.get("/readyz") for _ in range(10)))
    assert {r.status_code for r in responses} == {200}
    assert pool.conn.queries == 1


async def test_a_failed_check_is_reused_too_and_recovery_is_seen_after_the_moment() -> None:
    pool = _Pool(fail=OSError("down"))
    async with _client(pool, readyz_cache_s=0.05) as c:
        assert (await c.get("/readyz")).status_code == 503
        pool.conn.fail = None
        assert (await c.get("/readyz")).status_code == 503, "within the moment: the cached answer"
        await asyncio.sleep(0.06)
        assert (await c.get("/readyz")).status_code == 200
    assert pool.conn.queries == 2


def test_the_image_healthcheck_uses_the_probe_that_needs_no_key() -> None:
    """`/health` needs an API key once API_KEYS is set, so a HEALTHCHECK on it marks a keyed deployment unhealthy."""
    from app.config import ROOT

    healthcheck = (
        (ROOT / "Dockerfile").read_text(encoding="utf-8").split("HEALTHCHECK", 1)[1].split("\nCMD", 1)[0]
    )
    assert "/readyz'" in healthcheck and "/health'" not in healthcheck
