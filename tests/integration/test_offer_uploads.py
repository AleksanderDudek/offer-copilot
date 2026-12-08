"""mcp-offers reads uploaded offer files: file_ref → uploads row → blob store → document parsers."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from psycopg_pool import AsyncConnectionPool

from mcp_servers.offers import server
from retrieval.blobs import LocalBlobStore
from tests.doc_fixtures import make_pdf


async def upload(
    pool: AsyncConnectionPool[Any], store: LocalBlobStore, ref: str, data: bytes, name: str, purpose: str
) -> None:
    uri = await store.put(data, name)
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO uploads (id, filename, content_type, size_bytes, sha256, purpose, blob_uri) "
            "VALUES (%s, %s, 'application/octet-stream', %s, %s, %s, %s)",
            (ref, name, len(data), hashlib.sha256(data).hexdigest(), purpose, uri),
        )


async def test_parse_document_reads_uploads(
    clean_db: AsyncConnectionPool[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalBlobStore(tmp_path)
    monkeypatch.setattr(server, "_uploads", server.Uploads(clean_db, store))
    await upload(
        clean_db,
        store,
        "up_pdf",
        make_pdf([["Senior Data Engineer", "Spark, Airflow, dbt."]]),
        "offer.pdf",
        "offer",
    )
    await upload(clean_db, store, "up_cv", b"# My CV\n\nPython.", "cv.md", "profile")
    await upload(clean_db, store, "up_scan", make_pdf([[]]), "scan.pdf", "offer")

    parsed = await server.parse_document(file_ref="up_pdf")
    assert (parsed.source, parsed.format, parsed.filename) == ("document", "pdf", "offer.pdf")
    assert "Spark, Airflow" in parsed.text

    with pytest.raises(ToolError, match="profile upload, not an offer"):
        await server.parse_document(file_ref="up_cv")
    with pytest.raises(ToolError, match="unknown file_ref"):
        await server.parse_document(file_ref="up_missing")
    with pytest.raises(ToolError, match="no text layer"):
        await server.parse_document(file_ref="up_scan")

    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT blob_uri FROM uploads WHERE id = 'up_pdf'")
        row = await cur.fetchone()
    assert row is not None
    await store.delete(row["blob_uri"])
    with pytest.raises(ToolError, match="no longer stored"):
        await server.parse_document(file_ref="up_pdf")
