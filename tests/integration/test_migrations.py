import uuid
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from app.db import apply_migrations


async def test_migrations_idempotent(migrated_url: str) -> None:
    assert await apply_migrations(migrated_url) == []


async def test_expected_tables_exist(pool: AsyncConnectionPool[Any]) -> None:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        )
        names = {r["table_name"] for r in await cur.fetchall()}
    for t in [
        "documents",
        "chunks",
        "skill_taxonomy",
        "kg_extractions",
        "kg_entities",
        "kg_relations",
        "kg_communities",
        "kg_resolution_cache",
        "runs",
        "run_events",
        "applications",
        "audit_log",
        "uploads",
    ]:
        assert t in names


async def test_vector_roundtrip_and_tsv(clean_db: AsyncConnectionPool[Any]) -> None:
    import numpy as np

    doc_id, chunk_id = uuid.uuid4(), uuid.uuid4()
    async with clean_db.connection() as conn:
        await conn.execute(
            "INSERT INTO documents (id, path, title, content, content_hash) VALUES (%s,'a.md','A','x','h')",
            (doc_id,),
        )
        await conn.execute(
            "INSERT INTO chunks (id, doc_id, ord, heading, text, content_hash, embedding, embedding_model)"
            " VALUES (%s,%s,0,'Projects','Built an MCP server','h',%s,'hash:4')",
            (chunk_id, doc_id, np.array([1.0, 0.0, 0.0, 0.0])),
        )
        cur = await conn.execute(
            "SELECT 1 - (embedding <=> %s) AS sim, tsv @@ to_tsquery('simple','mcp') AS hit FROM chunks",
            (np.array([1.0, 0.0, 0.0, 0.0]),),
        )
        row = await cur.fetchone()
    assert row is not None
    assert row["sim"] == pytest.approx(1.0)
    assert row["hit"] is True


async def test_relation_requires_evidence(clean_db: AsyncConnectionPool[Any]) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    async with clean_db.connection() as conn:
        for eid, name in [(a, "Python"), (b, "Offer Copilot")]:
            await conn.execute(
                "INSERT INTO kg_entities (id, type, name, canonical_name, evidence_chunk_ids)"
                " VALUES (%s,'Technology',%s,%s,%s)",
                (eid, name, name, [uuid.uuid4()]),
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute(
                "INSERT INTO kg_relations (id, src, dst, type, evidence_chunk_ids) VALUES (%s,%s,%s,'USED_IN','{}')",
                (uuid.uuid4(), a, b),
            )


async def test_kb_state_records_the_search_sync(pool: AsyncConnectionPool[Any]) -> None:
    """Migration 008 (specs/015): the version an external search index was last synced at."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'kb_state' AND column_name = 'search_synced_version'"
        )
        row = await cur.fetchone()
    assert row == {"data_type": "bigint", "is_nullable": "YES"}


async def test_only_document_and_chunk_writes_move_the_chunks_version(pool: AsyncConnectionPool[Any]) -> None:
    """Migration 009 (specs/015 review): the search index is behind only when what it copies changed."""

    async def versions() -> tuple[int, int]:
        async with pool.connection() as conn:
            cur = await conn.execute("SELECT version, chunks_version FROM kb_state")
            row = await cur.fetchone()
        assert row is not None
        return int(row["version"]), int(row["chunks_version"])

    version, chunks = await versions()
    async with pool.connection() as conn:
        await conn.execute(
            "DELETE FROM kg_communities WHERE false"
        )  # a statement trigger fires on no rows too
    assert await versions() == (version + 1, chunks)
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM chunks WHERE false")
    assert await versions() == (version + 2, chunks + 1)
