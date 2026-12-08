"""specs/007 AC4–AC7 over HTTP: offer uploads, file runs, deleting a run, retention."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT
from app.main import Overrides
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.api_harness import ADMIN, api_settings, parse_sse, serve
from tests.doc_fixtures import make_pdf
from tests.graph_fakes import FakeTools, Script

OFFER_MD = (
    "# Senior AI Engineer at Acme\n\nRequirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. "
    "B2B, remote, salary 25-30k PLN.\n\n"
) * 6


@pytest.fixture
async def seeded(
    clean_db: AsyncConnectionPool[Any], fakes: dict[str, FakeChatModel]
) -> AsyncConnectionPool[Any]:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, ROOT / "data" / "profile.example", emb)
    await build_graph(clean_db, emb, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    fakes["primary"].responder = Script()
    return clean_db


@pytest.fixture
async def client(
    seeded: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(api_settings(migrated_url, tmp_path)) as c:
        yield c


def file(name: str, data: bytes, content_type: str = "application/octet-stream") -> dict[str, Any]:
    return {"file": (name, data, content_type)}


async def scalar(pool: AsyncConnectionPool[Any], sql: str, *args: Any) -> Any:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, args)
        row = await cur.fetchone()
    return None if row is None else next(iter(row.values()))


async def test_upload_offer_files(client: httpx.AsyncClient, seeded: AsyncConnectionPool[Any]) -> None:
    data = OFFER_MD.encode()
    r = await client.post("/uploads", files=file("offer.md", data, "text/markdown"))
    assert r.status_code == 201
    body = r.json()
    assert body["file_ref"].startswith("up_") and body["filename"] == "offer.md"
    assert body["size_bytes"] == len(data) and body["sha256"] == hashlib.sha256(data).hexdigest()
    assert body["deduplicated"] is False

    again = (await client.post("/uploads", files=file("renamed.md", data))).json()
    assert again["file_ref"] == body["file_ref"] and again["deduplicated"] is True
    assert await scalar(seeded, "SELECT count(*) FROM uploads") == 1
    assert await scalar(seeded, "SELECT count(*) FROM audit_log WHERE action = 'upload.created'") == 1

    pdf = await client.post("/uploads", files=file("offer.pdf", make_pdf([["Data Engineer", "Spark."]])))
    assert pdf.status_code == 201 and pdf.json()["content_type"] == "application/pdf"

    refused = {
        "setup.exe": (b"MZ\x90\x00", 415),
        "fake.pdf": (b"just text pretending", 415),
        "binary.md": (b"\x00\x01\x02\xff" * 10, 415),
        "empty.md": (b"", 422),
    }
    for name, (payload, status) in refused.items():
        r = await client.post("/uploads", files=file(name, payload))
        assert r.status_code == status, (name, r.text)
        assert r.json()["detail"]


async def test_upload_size_is_checked_before_the_body_is_read(
    seeded: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    async with serve(api_settings(migrated_url, tmp_path, upload_max_bytes=1000)) as c:
        ok = await c.post("/uploads", files=file("offer.md", OFFER_MD.encode()[:900]))
        assert ok.status_code == 201
        # over the limit, but within the multipart allowance: the route's own cap answers
        over = await c.post("/uploads", files=file("offer.md", b"x" * 5000))
        assert over.status_code == 413 and "MB" in over.json()["detail"]
        # far over: refused from Content-Length alone
        huge = await c.post("/uploads", files=file("offer.md", b"x" * 200_000))
        assert huge.status_code == 413

        async def body() -> AsyncIterator[bytes]:
            yield b"--x\r\n"

        chunked = await c.post(
            "/uploads", content=body(), headers={"Content-Type": "multipart/form-data; boundary=x"}
        )
        assert chunked.status_code == 411
    assert await scalar(seeded, "SELECT count(*) FROM uploads") == 1


def blobs(tmp_path: Path) -> list[Path]:
    return [p for p in (tmp_path / "uploads").rglob("*") if p.is_file()]


async def test_run_from_an_uploaded_file(
    client: httpx.AsyncClient, seeded: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    ref = (await client.post("/uploads", files=file("acme-offer.md", OFFER_MD.encode()))).json()["file_ref"]

    for bad in ({"input": OFFER_MD, "file_ref": ref}, {}, {"file_ref": "up_0123456789abcdef"}):
        r = await client.post("/runs", json=bad)
        assert r.status_code == 422, bad

    run_id = (await client.post("/runs", json={"file_ref": ref})).json()["run_id"]
    events = parse_sse((await client.get(f"/runs/{run_id}/events")).text)
    assert events[-1][0] == "awaiting_approval"
    assert any(d.get("tool") == "parse_document" for t, d in events if t == "tool_called")
    listing = (await client.get("/runs")).json()
    assert listing[0]["input"] == "acme-offer.md" and listing[0]["file_ref"] == ref
    created = await scalar(
        seeded, "SELECT details FROM audit_log WHERE action = 'run.created' AND run_id = %s", run_id
    )
    assert created["input_kind"] == "file" and created["principal"] == "local"

    # deleting the run takes its events, checkpoints and (now unused) offer file with it
    checkpoint_tables = ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
    before = {
        table: await scalar(seeded, f"SELECT count(*) FROM {table} WHERE thread_id = %s", run_id)
        for table in checkpoint_tables
    }
    assert before["checkpoints"] > 0 and before["checkpoint_blobs"] > 0, before
    assert len(blobs(tmp_path)) == 1
    assert (await client.delete(f"/runs/{run_id}")).status_code == 204
    assert (await client.get(f"/runs/{run_id}")).status_code == 404
    assert (await client.delete(f"/runs/{run_id}")).status_code == 404
    assert await scalar(seeded, "SELECT count(*) FROM run_events WHERE run_id = %s", run_id) == 0
    for table in checkpoint_tables:
        assert await scalar(seeded, f"SELECT count(*) FROM {table} WHERE thread_id = %s", run_id) == 0, table
    assert await scalar(seeded, "SELECT count(*) FROM uploads WHERE id = %s", ref) == 0
    assert blobs(tmp_path) == []  # the bytes, not only the row
    actions = await scalar(
        seeded, "SELECT array_agg(action ORDER BY id) FROM audit_log WHERE entity_id IN (%s, %s)", run_id, ref
    )
    assert "run.deleted" in actions and "upload.deleted" in actions


async def test_a_shared_upload_survives_deleting_one_run(
    client: httpx.AsyncClient, seeded: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    ref = (await client.post("/uploads", files=file("offer.md", OFFER_MD.encode()))).json()["file_ref"]
    first = (await client.post("/runs", json={"file_ref": ref})).json()["run_id"]
    await client.get(f"/runs/{first}/events")
    second = (await client.post("/runs", json={"file_ref": ref})).json()["run_id"]
    await client.get(f"/runs/{second}/events")
    assert (await client.delete(f"/runs/{first}")).status_code == 204
    assert await scalar(seeded, "SELECT count(*) FROM uploads WHERE id = %s", ref) == 1
    assert (await client.get(f"/runs/{second}")).status_code == 200
    assert len(blobs(tmp_path)) == 1
    assert (await client.delete(f"/runs/{second}")).status_code == 204  # the last run that used it
    assert await scalar(seeded, "SELECT count(*) FROM uploads WHERE id = %s", ref) == 0
    assert blobs(tmp_path) == []


class BlockingTools(FakeTools):
    """Holds ``fetch_offer`` until released, so a run is reliably still executing."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> Any:
        if tool == "fetch_offer":
            await self.release.wait()
        return await super().call(server, tool, args)


async def test_an_executing_run_cannot_be_deleted(
    seeded: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    tools = BlockingTools()
    async with serve(api_settings(migrated_url, tmp_path), Overrides(tools=tools)) as c:
        run_id = (await c.post("/runs", json={"input": "https://justjoin.it/job-offer/acme-ai"})).json()[
            "run_id"
        ]
        r = await c.delete(f"/runs/{run_id}")
        assert r.status_code == 409 and "executing" in r.json()["detail"]
        tools.release.set()
        await c.get(f"/runs/{run_id}/events")
        assert (await c.delete(f"/runs/{run_id}")).status_code == 204


async def test_retention_sweep(seeded: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path) -> None:
    settings = api_settings(migrated_url, tmp_path, retention_days=7, audit_retention_days=30)
    async with serve(settings) as c:
        old = (await c.post("/runs", json={"input": "too short"})).json()["run_id"]
        await c.get(f"/runs/{old}/events")  # ends in error: a finished run
        waiting = (await c.post("/runs", json={"input": OFFER_MD})).json()["run_id"]
        await c.get(f"/runs/{waiting}/events")  # awaiting a decision: never swept
        fresh = (await c.post("/runs", json={"input": "also too short"})).json()["run_id"]
        await c.get(f"/runs/{fresh}/events")
        orphan = (await c.post("/uploads", files=file("never-run.md", OFFER_MD.encode()))).json()["file_ref"]
        async with seeded.connection() as conn:
            await conn.execute(
                "UPDATE runs SET updated_at = now() - interval '8 days' WHERE id = ANY(%s)", ([old, waiting],)
            )
            await conn.execute(
                "UPDATE uploads SET created_at = now() - interval '2 days' WHERE id = %s", (orphan,)
            )
            await conn.execute(
                "INSERT INTO audit_log (actor, action, entity, ts) "
                "VALUES ('system', 'test.ancient', 'test', now() - interval '40 days')"
            )

        assert (await c.post("/admin/retention")).status_code in (401, 403)
        result = (await c.post("/admin/retention", headers=ADMIN)).json()
        assert result == {"runs": 1, "audit_rows": 1, "uploads": 1}
        assert (await c.get(f"/runs/{old}")).status_code == 404
        assert (await c.get(f"/runs/{waiting}")).json()["status"] == "awaiting_approval"
        assert (await c.get(f"/runs/{fresh}")).status_code == 200
        deleted = await scalar(
            seeded, "SELECT details FROM audit_log WHERE action = 'run.deleted' AND entity_id = %s", old
        )
        assert deleted["reason"] == "retention"


async def test_a_run_executing_elsewhere_is_not_deleted(
    client: httpx.AsyncClient, seeded: AsyncConnectionPool[Any]
) -> None:
    run_id = (await client.post("/runs", json={"input": "too short"})).json()["run_id"]
    await client.get(f"/runs/{run_id}/events")
    async with seeded.connection() as conn:  # another API replica picked it up meanwhile
        await conn.execute("UPDATE runs SET status = 'running' WHERE id = %s", (run_id,))
    r = await client.delete(f"/runs/{run_id}")
    assert r.status_code == 409 and "executing" in r.json()["detail"]
    assert (await client.post(f"/runs/{run_id}/retry")).status_code == 409
