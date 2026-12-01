"""PostgreSQL access: one async pool for the app, and a tiny forward-only migration runner.

The pool uses ``autocommit=True`` + ``dict_row`` + ``prepare_threshold=0`` because that is what
``langgraph-checkpoint-postgres`` requires, and sharing one pool keeps a single connection budget.
Multi-statement writes use ``async with conn.transaction()`` explicitly.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pgvector.psycopg import register_vector_async
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import ROOT

log = logging.getLogger(__name__)

MIGRATIONS_DIR = ROOT / "db" / "migrations"

CONNECTION_KWARGS: dict[str, Any] = {"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}


async def _configure(conn: AsyncConnection[Any]) -> None:
    await register_vector_async(conn)


async def create_pool(url: str, *, min_size: int = 1, max_size: int = 10) -> AsyncConnectionPool[Any]:
    """Open a pool whose connections understand the pgvector ``vector`` type.

    Call ``apply_migrations`` first: registering the vector type needs the extension to exist.
    """
    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        url,
        min_size=min_size,
        max_size=max_size,
        kwargs=CONNECTION_KWARGS,
        configure=_configure,
        open=False,
    )
    await pool.open(wait=True, timeout=30)
    return pool


def _load_migrations(directory: Path) -> list[tuple[str, bytes]]:
    return [(p.name, p.read_bytes()) for p in sorted(directory.glob("*.sql"))]


async def apply_migrations(url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply ``*.sql`` files in name order, each once, each in its own transaction.

    Returns the names applied in this call. A Postgres advisory lock serialises concurrent starts
    (API + MCP servers booting together in compose).
    """
    applied: list[str] = []
    migrations = _load_migrations(directory)
    async with await AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute("SELECT pg_advisory_lock(727274)")
        try:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            cur = await conn.execute("SELECT name FROM schema_migrations")
            done = {row[0] for row in await cur.fetchall()}
            for name, sql in migrations:
                if name in done:
                    continue
                async with conn.transaction():
                    await conn.execute(sql)
                    await conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (name,))
                applied.append(name)
                log.info("migration applied", extra={"migration": name})
        finally:
            await conn.execute("SELECT pg_advisory_unlock(727274)")
    return applied
