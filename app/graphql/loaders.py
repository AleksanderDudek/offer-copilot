"""DataLoaders, one set per GraphQL request (specs/010): a list of runs with nested details costs one batched
load, not one per run."""

from __future__ import annotations

import asyncio
from typing import Any

from strawberry.dataloader import DataLoader

from app.services.errors import NotFoundError
from app.services.runs import RunManager

DETAIL_CONCURRENCY = 8  # each detail reads the run row and its checkpoint


async def run_details(runs: RunManager, run_ids: list[str]) -> list[dict[str, Any] | None]:
    """``RunManager.get`` for each id, at most ``DETAIL_CONCURRENCY`` at a time; unknown ids give ``None``."""
    slots = asyncio.Semaphore(DETAIL_CONCURRENCY)

    async def one(run_id: str) -> dict[str, Any] | None:
        async with slots:
            try:
                return await runs.get(run_id)
            except NotFoundError:
                return None

    return list(await asyncio.gather(*(one(r) for r in run_ids)))


async def run_summaries(runs: RunManager, run_ids: list[str]) -> list[dict[str, Any] | None]:
    """List rows for these runs in one query; unknown ids give ``None``."""
    rows = await runs.summaries(run_ids)
    return [rows.get(r) for r in run_ids]


class Loaders:
    def __init__(self, runs: RunManager) -> None:
        # looked up at call time, so tests can count the batches
        self.run_detail: DataLoader[str, dict[str, Any] | None] = DataLoader(
            load_fn=lambda ids: run_details(runs, ids)
        )
        self.run_summary: DataLoader[str, dict[str, Any] | None] = DataLoader(
            load_fn=lambda ids: run_summaries(runs, ids)
        )
