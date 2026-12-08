"""Append-only audit trail (``audit_log``): tracker changes and human decisions.

Details are deliberately small and flat — ids, statuses, counts, field names — so the trail can be kept after
the run or profile it describes is deleted without retaining CV, message or offer text.
"""

from __future__ import annotations

import json
from contextvars import ContextVar
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, field_validator

from agentkit.tracing import current_trace_id

Actor = Literal["user", "agent", "system"]
Entity = Literal["application", "run", "profile", "upload", "legacy_import"]

# Who called the API (``key:<id>`` or ``local``), set per request by the API guard. Background work started by
# a request (a run) inherits it; MCP servers in other processes do not.
current_principal: ContextVar[str | None] = ContextVar("audit_principal", default=None)

MAX_DETAILS_BYTES = 2048
MAX_STRING_CHARS = 200

Scalar = str | int | float | bool | None


class AuditEntry(BaseModel):
    actor: Actor
    action: str = Field(pattern=r"^[a-z_]+\.[a-z_]+$")
    entity: Entity
    entity_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    details: dict[str, Scalar | list[Scalar]] = Field(default_factory=dict)

    @field_validator("details")
    @classmethod
    def _small_and_flat(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key, value in v.items():
            values = value if isinstance(value, list) else [value]
            if any(isinstance(x, str) and len(x) > MAX_STRING_CHARS for x in values):
                raise ValueError(
                    f"details[{key!r}]: strings longer than {MAX_STRING_CHARS} chars are content, not audit"
                )
        if len(json.dumps(v, default=str)) > MAX_DETAILS_BYTES:
            raise ValueError(f"details larger than {MAX_DETAILS_BYTES} bytes")
        return v


async def record(conn: AsyncConnection[Any], entry: AuditEntry) -> int:
    """Insert one row on ``conn`` (join the caller's transaction to make change + audit atomic). The calling
    principal, when known, is added as ``details.principal``."""
    details = dict(entry.details)
    if (principal := current_principal.get()) is not None:
        details.setdefault("principal", principal)
    cur = await conn.execute(
        """INSERT INTO audit_log (actor, action, entity, entity_id, run_id, trace_id, details)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (
            entry.actor,
            entry.action,
            entry.entity,
            entry.entity_id,
            entry.run_id,
            entry.trace_id or current_trace_id(),
            Jsonb(details),
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row["id"] if isinstance(row, dict) else row[0])


async def record_on(pool: AsyncConnectionPool[Any], entry: AuditEntry) -> int:
    async with pool.connection() as conn:
        return await record(conn, entry)


async def query(
    pool: AsyncConnectionPool[Any],
    *,
    entity: str | None = None,
    entity_id: str | None = None,
    run_id: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Newest first. Filters combine with AND; ``None`` means "any"."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT id, ts, actor, action, entity, entity_id, run_id, trace_id, details FROM audit_log
               WHERE (%(entity)s::text IS NULL OR entity = %(entity)s)
                 AND (%(entity_id)s::text IS NULL OR entity_id = %(entity_id)s)
                 AND (%(run_id)s::text IS NULL OR run_id = %(run_id)s)
               ORDER BY id DESC LIMIT %(limit)s""",
            {"entity": entity, "entity_id": entity_id, "run_id": run_id, "limit": max(1, min(limit, 500))},
        )
        return [dict(r) for r in await cur.fetchall()]


async def prune(pool: AsyncConnectionPool[Any], keep_days: int) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT prune_audit_log(%s) AS removed", (keep_days,))
        row = await cur.fetchone()
    assert row is not None
    return int(row["removed"])
