"""Small async cache for tool results (ADR 0014): Redis, process memory or nothing, behind one interface.

Values are JSON-compatible (dicts, lists, strings, numbers). Keys are namespaced strings; :func:`cache_key` turns
structured arguments into a stable hash. The Redis backend fails open: when Redis cannot be reached the cache
behaves as empty (a miss, a dropped write), logs one warning and stops trying for ``retry_after_s`` so an outage
does not add a connect timeout to every call.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Literal, Protocol

log = logging.getLogger("agentkit.cache")

Backend = Literal["auto", "redis", "memory", "none"]
REDIS_PREFIX = "oc:cache:"


class Cache(Protocol):
    name: str

    async def get(self, key: str) -> Any | None: ...

    async def set(self, key: str, value: Any, ttl_s: int) -> None: ...

    async def clear(self, prefix: str) -> bool:
        """Drop every entry whose key starts with ``prefix``; False when that could not be done (retry later)."""
        ...


def cache_key(*parts: Any) -> str:
    """SHA-256 of the canonical JSON of ``parts`` (dict order does not matter)."""
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


class NullCache:
    name = "none"

    async def get(self, key: str) -> Any | None:
        return None

    async def set(self, key: str, value: Any, ttl_s: int) -> None:
        return None

    async def clear(self, prefix: str) -> bool:
        return True


class MemoryCache:
    """LRU with per-entry expiry, bounded by entries and by size (characters of JSON). Values are stored as JSON
    text, so callers never share mutable objects. Expired entries are swept on every write, so text whose time is
    up does not stay in memory just because nobody asks for it again."""

    name = "memory"

    def __init__(
        self,
        max_entries: int = 2048,
        max_chars: int = 32_000_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max_entries
        self.max_chars = max_chars
        self.clock = clock
        self._data: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._chars = 0

    def _drop(self, key: str) -> None:
        self._chars -= len(self._data.pop(key)[1])

    async def get(self, key: str) -> Any | None:
        item = self._data.get(key)
        if item is None:
            return None
        expires, raw = item
        if expires <= self.clock():
            self._drop(key)
            return None
        self._data.move_to_end(key)
        return json.loads(raw)

    async def set(self, key: str, value: Any, ttl_s: int) -> None:
        raw = json.dumps(value, ensure_ascii=False)
        now = self.clock()
        for k in [k for k, (expires, _) in self._data.items() if expires <= now]:
            self._drop(k)
        if key in self._data:
            self._drop(key)
        if len(raw) > self.max_chars:
            return  # larger than the whole cache: not worth evicting everything for
        self._data[key] = (now + ttl_s, raw)
        self._chars += len(raw)
        while len(self._data) > self.max_entries or self._chars > self.max_chars:
            self._drop(next(iter(self._data)))  # least recently used

    async def clear(self, prefix: str) -> bool:
        for key in [k for k in self._data if k.startswith(prefix)]:
            self._drop(key)
        return True

    @property
    def chars(self) -> int:
        return self._chars

    def __len__(self) -> int:
        return len(self._data)


class RedisCache:
    name = "redis"

    def __init__(
        self, client: Any, retry_after_s: float = 30.0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.client = client  # redis.asyncio.Redis
        self.retry_after_s = retry_after_s
        self.clock = clock
        self._down_until = 0.0

    def _available(self) -> bool:
        return self.clock() >= self._down_until

    def _failed(self, exc: BaseException) -> None:
        if self._down_until == 0.0 or self.clock() >= self._down_until:
            log.warning(
                "cache unavailable, continuing without it",
                extra={"backend": "redis", "error": repr(exc)[:200], "retry_after_s": self.retry_after_s},
            )
        self._down_until = self.clock() + self.retry_after_s

    async def get(self, key: str) -> Any | None:
        if not self._available():
            return None
        try:
            raw = await self.client.get(REDIS_PREFIX + key)
        except Exception as exc:
            self._failed(exc)
            return None
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:  # not ours, or damaged: a miss (the next write replaces it)
            return None

    async def set(self, key: str, value: Any, ttl_s: int) -> None:
        if not self._available():
            return
        try:
            await self.client.set(REDIS_PREFIX + key, json.dumps(value, ensure_ascii=False), ex=ttl_s)
        except Exception as exc:
            self._failed(exc)

    async def clear(self, prefix: str) -> bool:
        if not self._available():
            return False
        try:
            batch: list[Any] = []
            async for key in self.client.scan_iter(match=REDIS_PREFIX + prefix + "*", count=500):
                batch.append(key)
                if len(batch) >= 500:
                    await self.client.delete(*batch)
                    batch = []
            if batch:
                await self.client.delete(*batch)
        except Exception as exc:
            self._failed(exc)
            return False
        return True


def make_cache(backend: Backend = "auto", redis_url: str | None = None, max_entries: int = 2048) -> Cache:
    """``auto``: Redis when ``redis_url`` is set, else process memory. ``none`` turns caching off."""
    if backend == "none":
        return NullCache()
    if backend == "memory" or (backend == "auto" and not redis_url):
        return MemoryCache(max_entries)
    if not redis_url:
        raise ValueError("CACHE_BACKEND=redis needs REDIS_URL")
    from redis.asyncio import from_url

    return RedisCache(from_url(redis_url, socket_connect_timeout=1, socket_timeout=1))
