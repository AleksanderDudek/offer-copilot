"""Data retention: delete a run with everything derived from it; sweep old finished runs.

A deleted run leaves exactly one trace: a ``run.deleted`` audit row with no content (see ``app.audit``).
Endpoints (``DELETE /runs/{id}``) and the periodic sweep are wired in the API stage.
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Protocol

from psycopg_pool import AsyncConnectionPool

from app.audit import Actor, AuditEntry, record

log = logging.getLogger(__name__)

FINISHED = ("done", "rejected", "stopped", "error")


class ThreadDeleter(Protocol):
    """What retention needs from a LangGraph checkpointer (``AsyncPostgresSaver`` has it)."""

    async def adelete_thread(self, thread_id: str) -> None: ...


async def delete_run(
    pool: AsyncConnectionPool[Any],
    checkpointer: ThreadDeleter,
    run_id: str,
    *,
    actor: Actor = "user",
    reason: Literal["request", "retention"] = "request",
    older_than_days: int | None = None,
) -> bool:
    """Remove the run row, its events (cascade) and its checkpoints. Returns False if there was nothing to delete:
    no such run, a run that is executing (in any process: the status is the shared truth), or — for the
    retention sweep — one that is not finished or was touched since it was selected."""
    sql = "DELETE FROM runs WHERE id = %s AND status <> 'running'"
    params: list[Any] = [run_id]
    if older_than_days is not None:
        sql += " AND status = ANY(%s) AND updated_at < now() - make_interval(days => %s)"
        params += [list(FINISHED), older_than_days]
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(sql + " RETURNING status, created_at", params)
        row = await cur.fetchone()
        if row is None:
            return False
        await record(
            conn,
            AuditEntry(
                actor=actor,
                action="run.deleted",
                entity="run",
                entity_id=run_id,
                run_id=run_id,
                details={
                    "status": row["status"],
                    "reason": reason,
                    "created_at": row["created_at"].isoformat(),
                },
            ),
        )
    # Checkpoints live in LangGraph's tables; deleting them after the row means a crash in between leaves an
    # orphaned thread (harmless, swept again) rather than a run whose state is gone.
    await checkpointer.adelete_thread(run_id)
    return True


async def sweep_runs(
    pool: AsyncConnectionPool[Any], checkpointer: ThreadDeleter, older_than_days: int
) -> list[str]:
    """Delete finished runs last updated more than ``older_than_days`` ago. Runs in progress or waiting
    for a decision are never swept."""
    if older_than_days < 1:
        raise ValueError("older_than_days must be >= 1")
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT id FROM runs WHERE status = ANY(%s)
                 AND updated_at < now() - make_interval(days => %s) ORDER BY updated_at""",
            (list(FINISHED), older_than_days),
        )
        ids = [r["id"] for r in await cur.fetchall()]
    deleted = [
        rid
        for rid in ids
        if await delete_run(
            pool, checkpointer, rid, actor="system", reason="retention", older_than_days=older_than_days
        )
    ]
    if deleted:
        log.info("retention sweep", extra={"deleted_runs": len(deleted), "older_than_days": older_than_days})
    return deleted
