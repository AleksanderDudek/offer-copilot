"""specs/012 AC3: the cost model's database source sums ``llm_called`` events per task, with measured cache tokens,
over runs of one mode that reached a decision; running runs, the other mode and the eval-only judge are left out."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from scripts.cost_model import TaskTotals, usage_from_db


def event(task: str, tin: int, tout: int, cache_read: int = 0) -> dict[str, Any]:
    return {
        "task": task,
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "input_tokens": tin,
        "output_tokens": tout,
        "cache_read_tokens": cache_read,
        "cache_write_tokens": 0,
    }


async def test_usage_from_the_database(clean_db: AsyncConnectionPool[Any], migrated_url: str) -> None:
    runs = {
        "r1": (
            "full",
            "awaiting_approval",
            [event("writing", 3000, 1000, 1000), event("matching", 500, 100)],
        ),
        "r2": ("full", "done", [event("writing", 1000, 500), event("judge", 9999, 9999)]),
        "r3": ("full", "running", [event("writing", 7777, 7777)]),  # not at a decision yet
        "r4": ("quick", "awaiting_triage", [event("matching", 8888, 8888)]),  # the other mode
    }
    async with clean_db.connection() as conn:
        for run_id, (mode, status, events) in runs.items():
            await conn.execute(
                "INSERT INTO runs (id, input, status, mode) VALUES (%s, 'offer', %s, %s)",
                (run_id, status, mode),
            )
            for seq, data in enumerate(events):
                await conn.execute(
                    "INSERT INTO run_events (run_id, seq, type, data) VALUES (%s, %s, 'llm_called', %s)",
                    (run_id, seq, Jsonb(data)),
                )

    usage = await usage_from_db(migrated_url, days=30, mode="full")
    assert usage.runs == 2
    assert usage.tasks == {
        "writing": TaskTotals(calls=2, input_tokens=4000, output_tokens=1500, cache_read=1000),
        "matching": TaskTotals(calls=1, input_tokens=500, output_tokens=100),
    }
    quick = await usage_from_db(migrated_url, days=30, mode="quick")
    assert quick.runs == 1 and quick.tasks["matching"].input_tokens == 8888
