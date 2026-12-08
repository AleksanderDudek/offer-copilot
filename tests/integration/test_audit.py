"""Audit log (append-only), v3 schema and run retention — specs/001-audit-log-and-v3-schema."""

from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from app import audit
from app.audit import AuditEntry
from app.retention import delete_run, sweep_runs


class FakeCheckpointer:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted.append(thread_id)


async def columns(pool: AsyncConnectionPool[Any], table: str) -> set[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = %s", (table,)
        )
        return {r["column_name"] for r in await cur.fetchall()}


async def add_run(pool: AsyncConnectionPool[Any], run_id: str, status: str, age_days: int = 0) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            """INSERT INTO runs (id, input, status, updated_at, created_at)
               VALUES (%s, 'offer', %s, now() - make_interval(days => %s), now() - make_interval(days => %s))""",
            (run_id, status, age_days, age_days),
        )
        await conn.execute(
            "INSERT INTO run_events (run_id, seq, type) VALUES (%s, 1, 'node_started')", (run_id,)
        )


async def test_v3_schema(clean_db: AsyncConnectionPool[Any]) -> None:
    assert {"mode", "file_ref", "trace_id"} <= await columns(clean_db, "runs")
    assert "chunk_strategy" in await columns(clean_db, "chunks")
    assert {"id", "sha256", "purpose", "blob_uri"} <= await columns(clean_db, "uploads")
    async with clean_db.connection() as conn:
        for status in ("awaiting_triage", "stopped"):
            await conn.execute(
                "INSERT INTO runs (id, input, status, mode) VALUES (%s, 'x', %s, 'quick')", (status, status)
            )
        with pytest.raises(psycopg.errors.CheckViolation):
            await conn.execute("INSERT INTO runs (id, input, mode) VALUES ('m', 'x', 'turbo')")
        cur = await conn.execute("SELECT mode FROM runs WHERE id = 'stopped'")
        assert (await cur.fetchone()) == {"mode": "quick"}


async def test_record_and_query(clean_db: AsyncConnectionPool[Any]) -> None:
    for i, action in enumerate(["run.created", "run.decision", "run.retried"]):
        await audit.record_on(
            clean_db,
            AuditEntry(
                actor="user", action=action, entity="run", entity_id="r1", run_id="r1", details={"i": i}
            ),
        )
    await audit.record_on(
        clean_db,
        AuditEntry(actor="agent", action="application.created", entity="application", entity_id="a1"),
    )
    rows = await audit.query(clean_db, run_id="r1")
    assert [r["action"] for r in rows] == ["run.retried", "run.decision", "run.created"]
    assert rows[0]["details"] == {"i": 2} and rows[0]["ts"] is not None
    assert [r["entity_id"] for r in await audit.query(clean_db, entity="application")] == ["a1"]
    assert len(await audit.query(clean_db, limit=2)) == 2


async def test_audit_log_is_append_only(clean_db: AsyncConnectionPool[Any]) -> None:
    await audit.record_on(
        clean_db, AuditEntry(actor="system", action="run.deleted", entity="run", entity_id="old")
    )
    await audit.record_on(
        clean_db, AuditEntry(actor="system", action="run.deleted", entity="run", entity_id="new")
    )
    async with clean_db.connection() as conn:
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            await conn.execute("UPDATE audit_log SET actor = 'user'")
        with pytest.raises(psycopg.errors.RaiseException, match="prune_audit_log"):
            await conn.execute("DELETE FROM audit_log")
        # retention may only remove rows older than the window; age one row artificially
        await conn.execute("ALTER TABLE audit_log DISABLE TRIGGER audit_log_guard")
        await conn.execute("UPDATE audit_log SET ts = now() - interval '400 days' WHERE entity_id = 'old'")
        await conn.execute("ALTER TABLE audit_log ENABLE TRIGGER audit_log_guard")
        with pytest.raises(psycopg.errors.RaiseException, match="keep_days"):
            await conn.execute("SELECT prune_audit_log(0)")
    assert await audit.prune(clean_db, keep_days=365) == 1
    assert [r["entity_id"] for r in await audit.query(clean_db)] == ["new"]
    async with clean_db.connection() as conn:  # the bypass does not leak out of prune_audit_log
        with pytest.raises(psycopg.errors.RaiseException):
            await conn.execute("DELETE FROM audit_log")


async def test_delete_run_keeps_audit(clean_db: AsyncConnectionPool[Any]) -> None:
    cp = FakeCheckpointer()
    await add_run(clean_db, "r1", "done")
    assert await delete_run(clean_db, cp, "r1") is True
    assert await delete_run(clean_db, cp, "r1") is False
    assert cp.deleted == ["r1"]
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM run_events WHERE run_id = 'r1'")
        assert (await cur.fetchone()) == {"n": 0}
    [row] = await audit.query(clean_db, run_id="r1")
    assert (row["action"], row["actor"], row["details"]["status"], row["details"]["reason"]) == (
        "run.deleted",
        "user",
        "done",
        "request",
    )


async def test_sweep_only_old_finished_runs(clean_db: AsyncConnectionPool[Any]) -> None:
    cp = FakeCheckpointer()
    await add_run(clean_db, "old-done", "done", age_days=40)
    await add_run(clean_db, "old-error", "error", age_days=40)
    await add_run(clean_db, "old-waiting", "awaiting_approval", age_days=40)
    await add_run(clean_db, "new-done", "done", age_days=1)
    assert sorted(await sweep_runs(clean_db, cp, older_than_days=30)) == ["old-done", "old-error"]
    assert sorted(cp.deleted) == ["old-done", "old-error"]
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT id FROM runs ORDER BY id")
        assert [r["id"] for r in await cur.fetchall()] == ["new-done", "old-waiting"]
    assert {r["actor"] for r in await audit.query(clean_db, entity="run")} == {"system"}
    with pytest.raises(ValueError):
        await sweep_runs(clean_db, cp, older_than_days=0)
