"""specs/009 AC8, AC9: cache backends (memory LRU + TTL, Redis failing open, none), keys, query-embedding cache."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentkit.cache import REDIS_PREFIX, MemoryCache, NullCache, RedisCache, cache_key, make_cache
from agentkit.llm.embeddings import CachedQueryEmbedder, HashEmbedder


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeRedis:
    """The few redis.asyncio calls RedisCache makes, over a dict (``fail`` makes every call raise)."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.fail = False
        self.calls = 0

    def _maybe_fail(self) -> None:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")

    async def get(self, key: str) -> Any:
        self._maybe_fail()
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int) -> None:
        self._maybe_fail()
        self.data[key] = value

    async def scan_iter(self, match: str, count: int) -> AsyncIterator[str]:
        self._maybe_fail()
        prefix = match.rstrip("*")
        for key in [k for k in self.data if k.startswith(prefix)]:
            yield key

    async def delete(self, *keys: str) -> None:
        self._maybe_fail()
        for k in keys:
            self.data.pop(k, None)


def test_keys_are_stable_and_order_free() -> None:
    assert cache_key("search", {"a": 1, "b": [1, 2]}) == cache_key("search", {"b": [1, 2], "a": 1})
    assert cache_key("search", {"a": 1}) != cache_key("search", {"a": 2})
    assert len(cache_key("x")) == 64


async def test_memory_cache_expires_evicts_and_clears() -> None:
    clock = Clock()
    c = MemoryCache(max_entries=2, clock=clock)
    await c.set("p:a", {"v": [1]}, ttl_s=10)
    got = await c.get("p:a")
    assert got == {"v": [1]}
    got["v"].append(2)  # a copy: the cached value is untouched
    assert await c.get("p:a") == {"v": [1]}
    await c.set("p:b", 2, ttl_s=10)
    await c.get("p:a")  # a is now the most recent
    await c.set("q:c", 3, ttl_s=10)  # evicts b
    assert await c.get("p:b") is None and await c.get("p:a") == {"v": [1]}
    clock.now = 11
    assert await c.get("p:a") is None
    await c.set("p:d", 4, ttl_s=10)
    await c.clear("p:")
    assert await c.get("p:d") is None and await c.get("q:c") is None  # q:c expired too
    await c.set("q:e", 5, ttl_s=10)
    await c.clear("p:")
    assert await c.get("q:e") == 5


async def test_redis_cache_round_trip_and_clear() -> None:
    r = FakeRedis()
    c = RedisCache(r)
    await c.set("profile_kb:1:x", {"hits": []}, ttl_s=60)
    assert REDIS_PREFIX + "profile_kb:1:x" in r.data
    assert await c.get("profile_kb:1:x") == {"hits": []}
    await c.set("offers:fetch:y", "page", ttl_s=60)
    await c.clear("profile_kb:")
    assert await c.get("profile_kb:1:x") is None and await c.get("offers:fetch:y") == "page"


async def test_redis_outage_is_a_miss_with_one_warning(caplog: pytest.LogCaptureFixture) -> None:
    r, clock = FakeRedis(), Clock()
    c = RedisCache(r, retry_after_s=30, clock=clock)
    r.fail = True
    with caplog.at_level(logging.WARNING, logger="agentkit.cache"):
        assert await c.get("k") is None
        await c.set("k", 1, ttl_s=60)
        await c.clear("k")
        assert await c.get("k") is None
    assert r.calls == 1  # after the first failure the cache stops trying for retry_after_s
    assert len([rec for rec in caplog.records if "cache unavailable" in rec.getMessage()]) == 1
    r.fail = False
    clock.now = 31
    await c.set("k", 1, ttl_s=60)
    assert await c.get("k") == 1


async def test_null_cache_and_backend_choice() -> None:
    n = NullCache()
    await n.set("k", 1, ttl_s=1)
    assert await n.get("k") is None
    assert isinstance(make_cache("none", "redis://x"), NullCache)
    assert isinstance(make_cache("auto", None), MemoryCache)
    assert isinstance(make_cache("memory", "redis://localhost:6379/0"), MemoryCache)
    assert isinstance(make_cache("auto", "redis://localhost:6379/0"), RedisCache)
    with pytest.raises(ValueError, match="REDIS_URL"):
        make_cache("redis", None)


async def test_query_embeddings_are_computed_once() -> None:
    inner = HashEmbedder(64)
    calls: list[str] = []
    original = inner.embed_query

    async def counted(text: str) -> Any:
        calls.append(text)
        return await original(text)

    inner.embed_query = counted  # type: ignore[method-assign]
    emb = CachedQueryEmbedder(inner, max_entries=2)
    a1, a2 = await emb.embed_query("LangGraph"), await emb.embed_query("LangGraph")
    assert a1 is a2 and calls == ["LangGraph"] and emb.model_id == "hash:64"
    with pytest.raises(ValueError):
        a1[0] = 1.0  # shared vectors are read-only
    await emb.embed_query("Rust")
    await emb.embed_query("Kafka")  # evicts LangGraph
    await emb.embed_query("LangGraph")
    assert calls == ["LangGraph", "Rust", "Kafka", "LangGraph"]
    docs = await emb.embed_documents(["a", "b"])
    assert len(docs) == 2 and emb.hits == 1


async def test_memory_cache_is_bounded_by_size_and_sweeps_expired_entries() -> None:
    clock = Clock()
    cache = MemoryCache(max_entries=100, max_chars=100, clock=clock)
    await cache.set("a", "x" * 40, ttl_s=10)
    await cache.set("b", "y" * 40, ttl_s=100)
    await cache.get("a")  # a is now the most recently used
    await cache.set("c", "z" * 40, ttl_s=100)  # over 100 characters: b (least recently used) goes
    assert await cache.get("b") is None and await cache.get("a") is not None and cache.chars <= 100
    await cache.set("huge", "w" * 500, ttl_s=100)  # larger than the whole cache: not stored, nothing evicted
    assert await cache.get("huge") is None and len(cache) == 2
    clock.now = 50  # a expired; nobody asks for it, but the next write sweeps it
    await cache.set("d", "1", ttl_s=100)
    assert "a" not in cache._data and cache.chars == len('"' + "z" * 40 + '"') + len('"1"')
    await cache.set("d", "22", ttl_s=100)  # overwriting keeps the size right
    assert cache.chars == 42 + 4
    assert await cache.clear("") and len(cache) == 0 and cache.chars == 0


async def test_redis_cache_treats_damaged_values_as_misses_and_reports_failed_clears() -> None:
    redis = FakeRedis()
    cache = RedisCache(redis)
    redis.data[REDIS_PREFIX + "k"] = b"not json"
    assert await cache.get("k") is None
    assert await cache.clear("k") is True
    redis.fail = True
    assert await cache.clear("x") is False  # the caller keeps the old version and clears again later
    assert await cache.clear("x") is False  # inside the retry window: not attempted
    assert await NullCache().clear("x") is True
