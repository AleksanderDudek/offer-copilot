"""mcp-offers reads uploaded offer files: file_ref → uploads row → blob store → document parsers. The same path on
Azure Blob Storage (an SDK fake): uploaded through the API, read back by mcp-offers, and its failures (specs/015 T3,
AC5, AC6)."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from psycopg_pool import AsyncConnectionPool

from app import main
from mcp_servers.offers import server
from retrieval.azure.blobs import AzureBlobStore
from retrieval.blobs import BlobStore, LocalBlobStore
from tests.api_harness import ADMIN, api_settings, serve
from tests.azure_fakes import FakeContainerClient, http_error
from tests.doc_fixtures import make_pdf


async def upload(
    pool: AsyncConnectionPool[Any], store: BlobStore, ref: str, data: bytes, name: str, purpose: str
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


# --- Azure Blob Storage (SDK fake) ---------------------------------------------------------------------------

PDF = make_pdf([["Senior Data Engineer", "Spark, Airflow, dbt."]])


@pytest.fixture
def container(monkeypatch: pytest.MonkeyPatch, clean_db: AsyncConnectionPool[Any]) -> FakeContainerClient:
    """One fake container behind both the API (``make_blob_store`` in its lifespan) and mcp-offers."""
    fake = FakeContainerClient()
    monkeypatch.setattr(main, "make_blob_store", lambda kind, root: AzureBlobStore(fake))
    monkeypatch.setattr(server, "_uploads", server.Uploads(clean_db, AzureBlobStore(fake)))
    return fake


async def test_an_upload_lands_in_blob_storage_and_mcp_offers_reads_it(
    container: FakeContainerClient, migrated_url: str, tmp_path: Path
) -> None:
    async with serve(api_settings(migrated_url, tmp_path)) as c:
        r = await c.post("/uploads", files={"file": ("offer.pdf", PDF, "application/pdf")})
        assert r.status_code == 201, r.text
        ref = r.json()["file_ref"]
    assert list(container.blobs.values()) == [PDF]
    assert not (tmp_path / "uploads").exists()  # nothing written to the local directory
    assert container.closed  # the API closed the store on shutdown

    parsed = await server.parse_document(file_ref=ref)
    assert parsed.filename == "offer.pdf" and "Spark, Airflow" in parsed.text


async def test_blob_storage_failures_are_retryable_and_name_no_detail(
    container: FakeContainerClient,
    clean_db: AsyncConnectionPool[Any],
    migrated_url: str,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with serve(api_settings(migrated_url, tmp_path)) as c:
        ref = (await c.post("/uploads", files={"file": ("offer.pdf", PDF, "application/pdf")})).json()[
            "file_ref"
        ]
        container.fail_with = http_error(503)
        with caplog.at_level(logging.WARNING):
            r = await c.post(
                "/uploads", files={"file": ("other.md", b"# Data Engineer\n\nSpark.", "text/markdown")}
            )
        assert r.status_code == 503 and r.headers["retry-after"] == "60"
        assert r.json() == {"detail": "file storage is unavailable right now; try again in a minute"}

    with pytest.raises(ToolError, match="retry this call in a minute"):
        await server.parse_document(file_ref=ref)
    assert "secret-detail" not in caplog.text and "blob-name" not in caplog.text
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM uploads")
        row = await cur.fetchone()
    assert row is not None and row["n"] == 1  # the failed upload left no row behind


async def test_the_retention_sweep_survives_failed_and_foreign_deletes(
    container: FakeContainerClient, clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    azure = AzureBlobStore(container)
    await upload(clean_db, azure, "up_azure", PDF, "offer.pdf", "offer")
    await upload(
        clean_db, LocalBlobStore(tmp_path / "old"), "up_local", b"# Old\n\nPython.", "old.md", "offer"
    )
    async with clean_db.connection() as conn:
        await conn.execute("UPDATE uploads SET created_at = now() - interval '2 days'")

    container.fail_with = http_error(500)
    async with serve(api_settings(migrated_url, tmp_path)) as c:
        result = (await c.post("/admin/retention", headers=ADMIN)).json()
    assert result["uploads"] == 2  # both rows go; the blobs stay for the container's lifecycle rule
    async with clean_db.connection() as conn:
        cur = await conn.execute("SELECT count(*) AS n FROM uploads")
        row = await cur.fetchone()
    assert row is not None and row["n"] == 0
    assert len(container.blobs) == 1
