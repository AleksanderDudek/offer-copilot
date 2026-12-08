"""specs/009 AC6–AC8: profile-kb results cached under the index version (bumped by every write to the profile and
graph tables), offers pages cached by URL and fetch policy, and tools keep answering when Redis is down."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.cache import MemoryCache, RedisCache
from agentkit.llm.embeddings import HashEmbedder
from app.config import ROOT
from kg import graph_retrieval as gr
from kg.build import build_graph
from mcp_servers import common
from mcp_servers.offers import server as offers
from mcp_servers.offers.service import FetchedOffer, FetchPolicy, OfferFetchError
from mcp_servers.profile_kb.service import NAMESPACE, ProfileKB
from retrieval.ingest import ingest_profile
from tests.unit.test_cache import FakeRedis

EXAMPLE = ROOT / "data" / "profile.example"
TAX = ROOT / "data" / "taxonomy" / "skills.yaml"
EMB = HashEmbedder(256)


@pytest.fixture
async def indexed(clean_db: AsyncConnectionPool[Any]) -> AsyncConnectionPool[Any]:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    await build_graph(clean_db, EMB, TAX, extractor="rules")
    return clean_db


class Counting:
    def __init__(self, fn: Any) -> None:
        self.fn, self.calls = fn, 0

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return await self.fn(*args, **kwargs)


async def test_every_write_bumps_the_index_version(clean_db: AsyncConnectionPool[Any]) -> None:
    kb = ProfileKB(clean_db, EMB)
    v0 = await kb.index_version()
    await ingest_profile(clean_db, EXAMPLE, EMB)
    v1 = await kb.index_version()
    await build_graph(clean_db, EMB, TAX, extractor="rules")
    v2 = await kb.index_version()
    async with clean_db.connection() as conn:
        await conn.execute("DELETE FROM documents WHERE path = 'nothing.md'")  # even a no-op statement
    assert v0 < v1 < v2 < await kb.index_version()


async def test_search_is_cached_until_the_index_changes(
    indexed: AsyncConnectionPool[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = MemoryCache()
    kb = ProfileKB(indexed, EMB, cache=cache)
    search = Counting(kb.retriever.search)
    monkeypatch.setattr(kb.retriever, "search", search)
    graph = Counting(gr.graph_search)
    monkeypatch.setattr(gr, "graph_search", graph)

    first = await kb.search("LangGraph agents", 4)
    assert common._cache_status.get() == "miss"
    again = await kb.search("LangGraph agents", 4)
    assert common._cache_status.get() == "hit"
    assert again == first and search.calls == 1
    g1, g2 = await kb.graph_search("LangGraph"), await kb.graph_search("LangGraph")
    assert g1 == g2 and graph.calls == 1
    assert (
        await kb.search("LangGraph agents", 5)
    ).query == "LangGraph agents" and search.calls == 2  # other k

    async with indexed.connection() as conn:  # e.g. a profile upload: any write moves the version
        await conn.execute("UPDATE documents SET title = title")
    await kb.search("LangGraph agents", 4)
    assert search.calls == 3 and common._cache_status.get() == "miss"
    version = await kb.index_version()
    assert all(k.startswith(f"{NAMESPACE}:{version}:") for k in cache._data)  # older entries dropped


async def test_tools_answer_while_redis_is_down(indexed: AsyncConnectionPool[Any]) -> None:
    redis = FakeRedis()
    redis.fail = True
    kb = ProfileKB(indexed, EMB, cache=RedisCache(redis))
    assert (await kb.search("Python", 3)).hits
    assert (await kb.graph_search("Python")).match_type == "direct"


async def test_fetched_pages_are_cached_per_url_and_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    fail_next = [True]

    async def fake_fetch(url: str, policy: FetchPolicy, client: Any = None) -> FetchedOffer:
        calls.append(url)
        if fail_next.pop() if fail_next else False:
            raise OfferFetchError("timed out")
        return FetchedOffer(
            url=url, final_url=url, status=200, content_type="text/html", bytes=4, html="<p/>"
        )

    monkeypatch.setattr(offers, "_fetch", fake_fetch)
    monkeypatch.setattr(offers, "_cache", MemoryCache())
    monkeypatch.setattr(offers, "policy", lambda: FetchPolicy(allowed_domains=["justjoin.it"]))
    url = "https://justjoin.it/job-offer/acme"
    try:
        with pytest.raises(Exception, match="timed out"):
            await offers.fetch_offer(url)  # failures are not cached
        first = await offers.fetch_offer(url)
        second = await offers.fetch_offer(url)
        assert first == second and calls == [url, url] and common._cache_status.get() == "hit"
        monkeypatch.setattr(offers, "policy", lambda: FetchPolicy(allowed_domains=["nofluffjobs.com"]))
        await offers.fetch_offer(url)  # another allow-list: another key
        assert len(calls) == 3
    finally:
        if offers._http is not None:
            await offers._http.aclose()
            offers._http = None


async def test_a_deleted_profile_leaves_the_cache_without_another_call(
    indexed: AsyncConnectionPool[Any],
) -> None:
    """The watcher drops older entries after a change even when no tool is called (right to erasure)."""
    import asyncio

    cache = MemoryCache()
    kb = ProfileKB(indexed, EMB, cache=cache)
    try:
        await kb.search("LangGraph agents", 4)
        assert len(cache) == 1
        kb.start_watcher(interval_s=0.05)
        async with indexed.connection() as conn:
            await conn.execute("DELETE FROM documents")  # DELETE /profile
        for _ in range(100):
            if len(cache) == 0:
                break
            await asyncio.sleep(0.05)
        assert len(cache) == 0
    finally:
        await kb.close()


async def test_a_result_computed_across_a_change_is_not_kept(
    indexed: AsyncConnectionPool[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = MemoryCache()
    kb = ProfileKB(indexed, EMB, cache=cache)
    search = kb.retriever.search

    async def search_then_delete(*args: Any, **kwargs: Any) -> Any:
        result = await search(*args, **kwargs)
        async with indexed.connection() as conn:  # the profile is deleted while the result is computed
            await conn.execute("DELETE FROM documents")
        return result

    monkeypatch.setattr(kb.retriever, "search", search_then_delete)
    await kb.search("LangGraph agents", 4)
    assert len(cache) == 0


async def test_cache_is_bypassed_without_a_version_and_cleared_on_first_use(
    indexed: AsyncConnectionPool[Any],
) -> None:
    cache = MemoryCache()
    await cache.set(f"{NAMESPACE}:1:left-by-an-earlier-process", {"x": 1}, 3600)
    kb = ProfileKB(indexed, EMB, cache=cache)
    await kb.search("Python", 3)
    assert f"{NAMESPACE}:1:left-by-an-earlier-process" not in cache._data and len(cache) == 1
    async with indexed.connection() as conn:
        await conn.execute("DELETE FROM kb_state")
    try:
        assert await kb.index_version() is None
        assert (await kb.search("Python", 3)).hits and len(cache) == 0
    finally:
        async with indexed.connection() as conn:
            await conn.execute("INSERT INTO kb_state DEFAULT VALUES")


async def test_large_pages_are_not_cached_and_fragments_share_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes = {"small": 1000, "big": offers.CACHE_MAX_PAGE_BYTES + 1}
    calls: list[str] = []

    async def fake_fetch(url: str, policy: FetchPolicy, client: Any = None) -> FetchedOffer:
        calls.append(url)
        n = sizes["big" if "big" in url else "small"]
        return FetchedOffer(
            url=url, final_url=url, status=200, content_type="text/html", bytes=n, html="x" * n
        )

    cache = MemoryCache()
    monkeypatch.setattr(offers, "_fetch", fake_fetch)
    monkeypatch.setattr(offers, "_cache", cache)
    monkeypatch.setattr(offers, "policy", lambda: FetchPolicy(allowed_domains=["justjoin.it"]))
    try:
        await offers.fetch_offer("https://justjoin.it/job-offer/big")
        assert len(cache) == 0
        await offers.fetch_offer("https://justjoin.it/job-offer/acme#apply")
        await offers.fetch_offer("https://justjoin.it/job-offer/acme")
        assert len(calls) == 2 and len(cache) == 1
    finally:
        if offers._http is not None:
            await offers._http.aclose()
            offers._http = None


async def test_the_shared_client_keeps_no_cookies() -> None:
    import httpx

    jar = offers.no_cookies()
    response = httpx.Response(
        200,
        headers={"Set-Cookie": "sid=tracker123; Path=/"},
        request=httpx.Request("GET", "https://justjoin.it/"),
    )
    jar.extract_cookies(response)
    assert not list(jar.jar)
