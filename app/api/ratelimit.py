"""Per-principal rate limits: fixed one-minute windows, counted in Redis when configured, in memory otherwise.

A fixed window allows a burst of up to twice the limit across a window edge; for a single-user tool that is an
acceptable trade for one Redis round trip per request. A Redis outage lets requests through (logged), so the
limiter never takes the API down.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    limit: int
    remaining: int
    retry_after_s: int


class Limiter(Protocol):
    async def hit(self, key: str, limit: int, window_s: int = 60) -> Verdict: ...

    async def count(self, key: str, window_s: int = 60) -> int:
        """Hits in the current window, without adding one (0 when unknown or unavailable)."""
        ...


def _window(now: float, window_s: int) -> tuple[int, int]:
    """(window number, seconds until it ends)."""
    n = int(now // window_s)
    return n, max(1, int((n + 1) * window_s - now))


class MemoryLimiter:
    """Counts in this process. A key names a principal or a client address, so a finished window is forgotten at
    the first hit of the next one: nothing is kept longer than the window it counts plus the wait for that hit."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._counts: dict[str, tuple[int, int]] = {}  # key -> (window, count)
        self._window = -1

    async def hit(self, key: str, limit: int, window_s: int = 60) -> Verdict:
        window, left = _window(self.clock(), window_s)
        if window != self._window:  # a new window: drop the finished ones
            self._counts = {k: v for k, v in self._counts.items() if v[0] == window}
            self._window = window
        w, count = self._counts.get(key, (window, 0))
        count = count + 1 if w == window else 1
        self._counts[key] = (window, count)
        return Verdict(count <= limit, limit, max(0, limit - count), left)

    async def count(self, key: str, window_s: int = 60) -> int:
        window, _ = _window(self.clock(), window_s)
        w, c = self._counts.get(key, (window, 0))
        return c if w == window else 0


# a Redis counter outlives the end of its window by this many seconds, then Redis deletes it
REDIS_GRACE_S = 1


class RedisLimiter:
    def __init__(self, client: Any, clock: Callable[[], float] = time.time) -> None:
        self.client = client  # redis.asyncio.Redis
        self.clock = clock
        self._warned_at = 0.0

    async def hit(self, key: str, limit: int, window_s: int = 60) -> Verdict:
        window, left = _window(self.clock(), window_s)
        rkey = f"rl:{key}:{window}"
        try:
            async with self.client.pipeline(transaction=True) as pipe:
                count, _ = await pipe.incr(rkey).expire(rkey, left + REDIS_GRACE_S).execute()
        except Exception as exc:  # fail open: rate limiting is protection, not availability
            if self.clock() - self._warned_at > 60:
                self._warned_at = self.clock()
                log.warning("rate limiter unavailable, not limiting", extra={"error": repr(exc)[:200]})
            return Verdict(True, limit, limit, left)
        return Verdict(int(count) <= limit, limit, max(0, limit - int(count)), left)

    async def count(self, key: str, window_s: int = 60) -> int:
        window, _ = _window(self.clock(), window_s)
        try:
            value = await self.client.get(f"rl:{key}:{window}")
        except Exception:
            return 0
        return int(value or 0)
