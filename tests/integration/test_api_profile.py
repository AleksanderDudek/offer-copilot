"""specs/007 AC8–AC10 over HTTP: profile documents, deleting the profile, re-index progress.

Real ingest and the rules graph extractor over a temporary profile folder; agents are not involved (fake tools).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from app.main import Overrides
from tests.api_harness import ADMIN, api_settings, serve, wait_for
from tests.graph_fakes import FakeTools

CV = b"# Jane Doe\n\n## Experience\n\nSenior Python engineer: FastAPI, PostgreSQL, Kubernetes, LangGraph agents.\n"
NOTES = b"Side projects: a Rust CLI and a RAG demo with pgvector.\n"


@pytest.fixture
async def client(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> AsyncIterator[httpx.AsyncClient]:
    async with serve(api_settings(migrated_url, tmp_path), Overrides(tools=FakeTools())) as c:
        yield c


async def settled(client: httpx.AsyncClient) -> dict[str, Any]:
    """Wait for the re-index to finish (including a pass scheduled meanwhile), then list the documents."""

    async def check() -> dict[str, Any] | None:
        progress = (await client.get("/profile/rebuild")).json()
        if progress.get("status") in ("done", "error") and not progress.get("pending"):
            body: dict[str, Any] = (await client.get("/profile/documents")).json()
            return body
        return None

    result: dict[str, Any] = await wait_for(check)
    assert result["rebuild"]["status"] == "done", result["rebuild"]
    return result


async def count(pool: AsyncConnectionPool[Any], table: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(f"SELECT count(*) AS n FROM {table}")  # test-only, constant table names
        row = await cur.fetchone()
    assert row is not None
    return int(row["n"])


async def test_demo_profile_is_read_only(client: httpx.AsyncClient) -> None:
    started = await client.post("/admin/rebuild-index", headers=ADMIN)
    assert started.status_code == 202 and started.json()["status_url"] == "/admin/rebuild-index"
    docs = await settled(client)
    assert docs["demo"] is True and docs["documents"]
    assert {"ingest", "graph"} <= set(docs["rebuild"])
    first = docs["documents"][0]
    assert {"id", "path", "doc_type", "chunks", "updated_at"} <= set(first) and first["chunks"] > 0

    assert (await client.delete(f"/profile/documents/{first['id']}")).status_code == 409
    assert (await client.delete("/profile")).status_code == 409
    # the deprecated alias still works
    assert (await client.post("/admin/rebuild-graph", headers=ADMIN)).status_code == 202
    await settled(client)


async def test_profile_documents_lifecycle(
    client: httpx.AsyncClient, clean_db: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    added = await client.post("/profile/documents", files={"file": ("cv.md", CV)})
    assert added.status_code == 202 and "demo profile is no longer indexed" in added.json()["note"]
    docs = await settled(client)
    assert docs["demo"] is False and [d["path"] for d in docs["documents"]] == ["cv.md"]
    assert await count(clean_db, "kg_entities") > 0

    conflict = await client.post("/profile/documents", files={"file": ("cv.md", CV + b"More.\n")})
    assert conflict.status_code == 409 and "replace=true" in conflict.json()["detail"]
    replaced = await client.post(
        "/profile/documents", params={"replace": "true"}, files={"file": ("cv.md", CV + b"More.\n")}
    )
    assert replaced.status_code == 202
    assert (
        await client.post("/profile/documents", files={"file": ("page.html", b"<p>x</p>")})
    ).status_code == 415
    assert (await client.post("/profile/documents", files={"file": ("notes.txt", NOTES)})).status_code == 202
    docs = await settled(client)
    by_path = {d["path"]: d for d in docs["documents"]}
    assert set(by_path) == {"cv.md", "notes.txt"}

    removed = await client.delete(f"/profile/documents/{by_path['notes.txt']['id']}")
    assert removed.status_code == 202 and removed.json()["deleted"] == "notes.txt"
    assert not (tmp_path / "profile" / "notes.txt").exists()
    docs = await settled(client)
    assert [d["path"] for d in docs["documents"]] == ["cv.md"]
    assert (await client.delete("/profile/documents/00000000-0000-0000-0000-000000000000")).status_code == 404

    trail = [a["action"] for a in (await client.get("/audit", params={"entity": "profile"})).json()]
    assert {"profile.document_added", "profile.document_replaced", "profile.document_deleted"} <= set(trail)


async def test_delete_profile(
    client: httpx.AsyncClient, clean_db: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    await client.post("/profile/documents", files={"file": ("cv.md", CV)})
    await settled(client)
    async with clean_db.connection() as conn:  # the rules extractor finds no relations in a CV this small
        cur = await conn.execute("SELECT id, evidence_chunk_ids FROM kg_entities ORDER BY name LIMIT 2")
        a, b = await cur.fetchall()
        await conn.execute(
            "INSERT INTO kg_relations (id, src, dst, type, evidence_chunk_ids) VALUES (gen_random_uuid(), %s, %s, "
            "'RELATED_TO', %s) ON CONFLICT DO NOTHING",
            (a["id"], b["id"], a["evidence_chunk_ids"]),
        )
        await conn.execute(
            "INSERT INTO kg_communities (id, summary, entity_ids, members_hash) VALUES (990, 'x', %s, 'h') "
            "ON CONFLICT DO NOTHING",
            ([a["id"], b["id"]],),
        )
        await conn.execute(
            "INSERT INTO kg_resolution_cache (pair_key, same) VALUES ('a|b', true) ON CONFLICT DO NOTHING"
        )
    derived = ("kg_entities", "kg_relations", "kg_communities", "kg_resolution_cache")
    own = {table: await count(clean_db, table) for table in derived}
    assert all(own.values()), own
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT array_agg(id) AS ids FROM chunks")
        row = await cur.fetchone()
    own_chunks = row["ids"] if row else None
    assert own_chunks and await count(clean_db, "kg_extractions") > 0

    r = await client.delete("/profile")
    assert r.status_code == 202
    body = r.json()
    assert body["deleted"]["files"] == 1 and body["deleted"]["documents"] == 1
    assert {
        table: body["deleted"][table] for table in derived
    } == own  # every row of the graph, in one transaction
    assert "demo profile" in body["note"]
    async with (
        clean_db.connection() as conn
    ):  # chunks and cached extractions go by cascade from the documents
        for table, column in (("chunks", "id"), ("kg_extractions", "chunk_id")):
            cur = await conn.execute(
                f"SELECT count(*) AS n FROM {table} WHERE {column} = ANY(%s)", (own_chunks,)
            )
            left = await cur.fetchone()
            assert left is not None and left["n"] == 0, table
    assert not [p for p in (tmp_path / "profile").rglob("*") if p.is_file()]
    audit = (await client.get("/audit", params={"entity": "profile", "limit": 1})).json()[0]
    assert audit["action"] == "profile.deleted" and audit["details"]["documents"] == 1

    docs = await settled(client)  # the demo profile is indexed again
    assert docs["demo"] is True and docs["documents"]
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM chunks WHERE text ILIKE '%Jane Doe%'")
        row = await cur.fetchone()
    assert row is not None and row["n"] == 0  # nothing of the deleted profile is left
