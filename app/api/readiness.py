"""The readiness check behind ``GET /readyz`` (specs/014 AC8).

The probe needs no key, and the kubelet, the load balancer's health check and the image's HEALTHCHECK all poll
it. So one database query answers every probe that arrives while it runs (single flight), and its answer is
reused for ``READYZ_CACHE_S``: a burst of anonymous requests costs one connection, not one each.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from typing import Any


class Readiness:
    def __init__(self, timeout_s: float, cache_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self._timeout_s, self._cache_s, self._clock = timeout_s, cache_s, clock
        self._lock = asyncio.Lock()  # bound to the running loop on first use (Python ≥ 3.10)
        self._checked_at = -math.inf
        self._ready = False
        self._checks = 0  # how many queries have finished

    def _fresh(self) -> bool:
        return self._clock() - self._checked_at < self._cache_s

    async def check(self, state: Any) -> bool:
        """True when the database (``state.pool``) answers ``SELECT 1`` within the timeout."""
        if self._fresh():
            return self._ready
        seen = self._checks
        async with self._lock:
            # a query that finished while this probe waited answers it too, cached or not
            if self._checks == seen and not self._fresh():
                self._ready = await self._query(state)
                self._checked_at = self._clock()
                self._checks += 1
            return self._ready

    async def _query(self, state: Any) -> bool:
        try:
            async with asyncio.timeout(self._timeout_s):
                async with state.pool.connection() as conn:
                    await conn.execute("SELECT 1")
        except Exception:  # no pool yet, a refused connection, a timeout: all mean "do not send traffic here"
            return False
        return True
