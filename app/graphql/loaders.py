"""DataLoaders, one set per GraphQL operation (specs/010): a list of runs with nested details costs one batched
load, not one per run."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from strawberry.dataloader import DataLoader

from app.services.errors import NotFoundError
from app.services.runs import RunManager

# Run details loading at once in the whole process (each reads the run row and its checkpoint): the database pool
# (max 10) is shared with running graphs, their checkpoints and event writes, which must not queue behind a query.
DETAIL_CONCURRENCY = 4

Charge = Callable[[int], Awaitable[None]]


async def run_details(
    runs: RunManager, run_ids: list[str], slots: asyncio.Semaphore, charge: Charge | None = None
) -> list[dict[str, Any] | BaseException | None]:
    """``RunManager.get`` for each id, at most ``DETAIL_CONCURRENCY`` at a time across the process; unknown ids
    give ``None``, a failure fails only its own key. ``charge`` is billed first (the caller's read budget)."""
    if charge is not None:
        await charge(len(run_ids))

    async def one(run_id: str) -> dict[str, Any] | None:
        async with slots:
            try:
                return await runs.get(run_id)
            except NotFoundError:
                return None

    results = await asyncio.gather(*(one(r) for r in run_ids), return_exceptions=True)
    for r in results:
        if isinstance(r, BaseException) and not isinstance(r, Exception):
            raise r  # cancellation is not a per-key failure
    return list(results)


async def run_summaries(runs: RunManager, run_ids: list[str]) -> list[dict[str, Any] | None]:
    """List rows for these runs in one query; unknown ids give ``None``."""
    rows = await runs.summaries(run_ids)
    return [rows.get(r) for r in run_ids]


class Loaders:
    def __init__(self, runs: RunManager, slots: asyncio.Semaphore, charge: Charge | None = None) -> None:
        # the module functions are looked up at call time, so tests can count the batches
        self.run_detail: DataLoader[str, dict[str, Any] | None] = DataLoader(
            load_fn=lambda ids: run_details(runs, ids, slots, charge)
        )
        self.run_summary: DataLoader[str, dict[str, Any] | None] = DataLoader(
            load_fn=lambda ids: run_summaries(runs, ids)
        )
