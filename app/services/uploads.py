"""Uploaded files: type and content checks, blob storage, the ``uploads`` index, de-duplication, clean-up.

Offers are read back by mcp-offers (``parse_document(file_ref=...)``); profile documents go to the profile folder
instead (``app/services/profile.py``) but share :func:`check_file`.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import secrets
import zipfile
from dataclasses import asdict, dataclass
from pathlib import PurePath
from typing import Any, Literal

from psycopg_pool import AsyncConnectionPool

from app.audit import AuditEntry, record
from app.services.errors import (
    InvalidInputError,
    PayloadTooLargeError,
    ServiceUnavailableError,
    UnsupportedMediaError,
)
from retrieval.blobs import BlobNotFoundError, BlobStore, BlobUnavailableError

log = logging.getLogger(__name__)

Purpose = Literal["offer", "profile"]

CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
}
ALLOWED: dict[Purpose, frozenset[str]] = {
    "offer": frozenset(CONTENT_TYPES),
    "profile": frozenset({".pdf", ".docx", ".md", ".markdown", ".txt"}),
}
TEXT_EXTENSIONS = frozenset({".md", ".markdown", ".txt", ".html", ".htm"})
PROFILE_TEXT_MAX_BYTES = 1_000_000
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


def safe_filename(name: str) -> str:
    """The base name with only ``[A-Za-z0-9._ -]`` (others become ``_``); never empty, never hidden."""
    base = _SAFE_NAME.sub("_", PurePath(name.replace("\\", "/")).name).strip(" .")
    return base[:120] or "file"


def check_file(filename: str, data: bytes, purpose: Purpose, max_bytes: int) -> str:
    """Validate an upload; returns its extension. The content must match the extension: a renamed binary is
    refused before any parser sees it."""
    ext = PurePath(filename).suffix.lower()
    if ext not in ALLOWED[purpose]:
        kinds = ", ".join(sorted(e.lstrip(".").upper() for e in ALLOWED[purpose] if e != ".htm"))
        raise UnsupportedMediaError(f"{filename!r}: only {kinds} files can be uploaded as {purpose}")
    if not data:
        raise InvalidInputError(f"{filename!r} is empty")
    if len(data) > max_bytes:
        raise PayloadTooLargeError(f"{filename!r} is larger than {max_bytes / 1_000_000:g} MB")
    if purpose == "profile" and ext in TEXT_EXTENSIONS and len(data) > PROFILE_TEXT_MAX_BYTES:
        # a CV or notes file is a few KB; megabytes of text would only flood the index (and any LLM re-index)
        raise PayloadTooLargeError(f"{filename!r}: profile text documents are limited to 1 MB")
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        raise UnsupportedMediaError(f"{filename!r} is not a PDF file")
    if ext == ".docx" and not _is_docx(data):
        raise UnsupportedMediaError(f"{filename!r} is not a Word (.docx) document")
    if ext in TEXT_EXTENSIONS:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise UnsupportedMediaError(f"{filename!r} is not UTF-8 text") from exc
        if "\x00" in text:
            raise UnsupportedMediaError(f"{filename!r} is not a text file")
    return ext


def _is_docx(data: bytes) -> bool:
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return "word/document.xml" in zf.namelist()
    except zipfile.BadZipFile:
        return False


@dataclass(frozen=True)
class StoredUpload:
    file_ref: str
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    purpose: Purpose
    deduplicated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class UploadService:
    def __init__(self, pool: AsyncConnectionPool[Any], store: BlobStore, max_bytes: int) -> None:
        self.pool = pool
        self.store = store
        self.max_bytes = max_bytes

    async def save(self, filename: str, data: bytes, purpose: Purpose = "offer") -> StoredUpload:
        name = safe_filename(filename)
        ext = check_file(name, data, purpose, self.max_bytes)
        sha = hashlib.sha256(data).hexdigest()
        existing = await self._by_hash(purpose, sha)
        if existing is not None:
            return existing
        try:
            uri = await self.store.put(data, name)
        except BlobUnavailableError as exc:
            log.warning("upload not stored", extra={"error": str(exc)})
            raise ServiceUnavailableError(
                "file storage is unavailable right now; try again in a minute"
            ) from exc
        upload = StoredUpload(
            file_ref=f"up_{secrets.token_hex(8)}",
            filename=name,
            content_type=CONTENT_TYPES[ext],
            size_bytes=len(data),
            sha256=sha,
            purpose=purpose,
        )
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO uploads (id, filename, content_type, size_bytes, sha256, purpose, blob_uri) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (upload.file_ref, name, upload.content_type, len(data), sha, purpose, uri),
            )
            await record(
                conn,
                AuditEntry(
                    actor="user",
                    action="upload.created",
                    entity="upload",
                    entity_id=upload.file_ref,
                    details={"purpose": purpose, "size_bytes": len(data), "type": ext.lstrip(".")},
                ),
            )
        return upload

    async def _by_hash(self, purpose: Purpose, sha: str) -> StoredUpload | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, filename, content_type, size_bytes, sha256, purpose FROM uploads "
                "WHERE purpose = %s AND sha256 = %s ORDER BY created_at LIMIT 1",
                (purpose, sha),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        return StoredUpload(
            file_ref=row["id"],
            filename=row["filename"],
            content_type=row["content_type"],
            size_bytes=row["size_bytes"],
            sha256=row["sha256"],
            purpose=row["purpose"],
            deduplicated=True,
        )

    async def get(self, file_ref: str) -> dict[str, Any] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id, filename, content_type, size_bytes, sha256, purpose, created_at FROM uploads "
                "WHERE id = %s",
                (file_ref,),
            )
            row = await cur.fetchone()
        return None if row is None else dict(row)

    async def delete_if_unused(self, file_ref: str, *, reason: str) -> bool:
        """Delete an upload (row + blob) that no run references any more. Blobs are content-addressed, so the
        blob goes only when no other upload row points at it."""
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "DELETE FROM uploads u WHERE id = %s AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.file_ref = u.id) "
                "RETURNING blob_uri, purpose",
                (file_ref,),
            )
            row = await cur.fetchone()
            if row is None:
                return False
            cur = await conn.execute("SELECT 1 FROM uploads WHERE blob_uri = %s LIMIT 1", (row["blob_uri"],))
            shared = await cur.fetchone() is not None
            await record(
                conn,
                AuditEntry(
                    actor="system" if reason == "retention" else "user",
                    action="upload.deleted",
                    entity="upload",
                    entity_id=file_ref,
                    details={"purpose": row["purpose"], "reason": reason},
                ),
            )
        if not shared:
            try:
                await self.store.delete(row["blob_uri"])
            except (BlobUnavailableError, BlobNotFoundError) as exc:
                # the row is gone; the blob stays until a later sweep of the store or the container's lifecycle
                # rule (docs/azure.md) removes it. A failed delete must not stop the retention sweep.
                log.warning("blob not deleted", extra={"error": str(exc), "file_ref": file_ref})
        return True

    async def sweep_orphans(self, older_than_hours: float = 24) -> int:
        """Offer uploads that no run uses, older than ``older_than_hours`` (uploaded, then never analysed)."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT u.id FROM uploads u WHERE u.purpose = 'offer' "
                "AND u.created_at < now() - make_interval(secs => %s) "
                "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.file_ref = u.id)",
                (older_than_hours * 3600,),
            )
            ids = [r["id"] for r in await cur.fetchall()]
        return sum([await self.delete_if_unused(i, reason="retention") for i in ids])
