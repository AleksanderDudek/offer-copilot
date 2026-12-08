"""Per-provider concurrency limits (``max_concurrency`` in ``config/models.yaml``, ADR 0013).

``provider_slot(provider, limit)`` holds one of ``limit`` slots for the duration of a model call. Semaphores are
created lazily per event loop (tests and scripts run several loops in one process), so a limit is shared by every
task of the process running on that loop. ``limit=None`` means unlimited.
"""

from __future__ import annotations

import asyncio
import weakref
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

_semaphores: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, int], asyncio.Semaphore]
] = weakref.WeakKeyDictionary()


def _semaphore(provider: str, limit: int) -> asyncio.Semaphore:
    per_loop = _semaphores.setdefault(asyncio.get_running_loop(), {})
    key = (provider, limit)  # a changed limit (config reload) gets its own semaphore
    sem = per_loop.get(key)
    if sem is None:
        sem = per_loop[key] = asyncio.Semaphore(limit)
    return sem


@asynccontextmanager
async def provider_slot(provider: str, limit: int | None) -> AsyncIterator[None]:
    if not limit:
        yield
        return
    async with _semaphore(provider, limit):
        yield


def in_flight(provider: str, limit: int) -> int:
    """Slots of ``provider`` currently held on this loop (for tests and diagnostics)."""
    sem = _semaphores.get(asyncio.get_running_loop(), {}).get((provider, limit))
    return 0 if sem is None else limit - sem._value
