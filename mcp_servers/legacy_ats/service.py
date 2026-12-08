"""mcp-legacy-ats use cases: live status over SOAP (with the last export as a fallback) and the idempotent import
of the nightly CSV export."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import UTC, datetime
from typing import Any

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from app.audit import Actor, AuditEntry, record
from mcp_servers.legacy_ats.acl import (
    LegacyApplicationStatus,
    LegacyDataError,
    normalize_ref,
    row_hash,
    to_status,
)
from mcp_servers.legacy_ats.exports import ExportSource
from mcp_servers.legacy_ats.resilience import CircuitBreaker, LegacyUnavailableError, call_with_retry
from mcp_servers.legacy_ats.soap import SoapClient
from mcp_servers.legacy_ats.soap import record as soap_record

REQUIRED_COLUMNS = ("NR_OFERTY", "KOD_STATUSU")
MAX_ROWS = 10_000
MAX_REPORTED_REJECTS = 50


class ExportFormatError(ValueError):
    """The export file is not the CSV the ATS writes (encoding, separator, header)."""


class RejectedRow(BaseModel):
    line: int
    reason: str


class ImportReport(BaseModel):
    path: str
    file_sha256: str
    already_imported: bool = Field(description="the same file was imported before; nothing changed now")
    rows: int
    inserted: int
    updated: int
    unchanged: int = Field(description="identical to what is stored, or older than it")
    duplicates: int = Field(0, description="rows for an offer that appears again later in the file")
    rejected: int
    rejected_rows: list[RejectedRow] = Field(default_factory=list)


class _ImportedMeanwhile(Exception):
    """Another import of the same file committed first; this transaction is rolled back."""


class StatusAnswer(BaseModel):
    status: LegacyApplicationStatus
    live: bool = Field(description="false: the ATS is unreachable and this is the last nightly export")
    as_of: datetime | None = Field(
        None, description="when this status was recorded from an export (only when live is false)"
    )
    warning: str | None = None


def decode_export(data: bytes) -> str:
    """UTF-8 (with or without BOM) if it decodes, otherwise Windows-1250 — what the old ATS actually writes."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1250")
    except UnicodeDecodeError as exc:  # bytes cp1250 leaves undefined (0x81, 0x83, 0x88, 0x90, 0x98)
        raise ExportFormatError(
            f"the export is neither UTF-8 nor Windows-1250 (byte 0x{data[exc.start]:02X} at offset {exc.start})"
        ) from exc


def read_rows(data: bytes) -> list[tuple[int, dict[str, str]]]:
    """(line number, row) pairs; header names upper-cased and stripped."""
    text = decode_export(data)
    first_line = text.split("\n", 1)[0]
    delimiter = ";" if first_line.count(";") >= first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if reader.fieldnames is None:
        raise ExportFormatError("the export is empty")
    reader.fieldnames = [h.strip().upper() for h in reader.fieldnames]
    missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
    if missing:
        raise ExportFormatError(
            f"the export has no {', '.join(missing)} column(s); found: {', '.join(reader.fieldnames)[:200]}"
        )
    rows = []
    try:
        for row in reader:
            if reader.line_num - 1 > MAX_ROWS:
                raise ExportFormatError(f"the export has more than {MAX_ROWS} rows")
            if any((v or "").strip() for v in row.values() if isinstance(v, str)):
                rows.append((reader.line_num, {k: v for k, v in row.items() if isinstance(k, str)}))
    except csv.Error as exc:  # e.g. a field longer than the csv module's limit
        raise ExportFormatError(f"the export is not valid CSV near line {reader.line_num}: {exc}") from exc
    return rows


def map_rows(
    rows: list[tuple[int, dict[str, str]]],
) -> tuple[dict[str, LegacyApplicationStatus], list[RejectedRow], int]:
    """Valid records keyed by offer reference (the newest row per offer wins), rejects, duplicate count."""
    out: dict[str, LegacyApplicationStatus] = {}
    rejected: list[RejectedRow] = []
    duplicates = 0
    for line, row in rows:
        try:
            item = to_status(row, "csv")
        except LegacyDataError as exc:
            rejected.append(RejectedRow(line=line, reason=str(exc)[:200]))
            continue
        prev = out.get(item.offer_ref)
        if prev is not None:
            duplicates += 1
            # same rule as the upsert: an undated or older row never replaces a dated one
            if prev.updated_on and (item.updated_on is None or item.updated_on < prev.updated_on):
                continue
        out[item.offer_ref] = item
    return out, rejected, duplicates


_UPSERT = """
INSERT INTO legacy_ats_statuses AS s (offer_ref, status, status_code, status_label, position, updated_on,
    recruiter_note, row_hash, source, last_file_sha256)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (offer_ref) DO UPDATE SET status = EXCLUDED.status, status_code = EXCLUDED.status_code,
    status_label = EXCLUDED.status_label, position = EXCLUDED.position, updated_on = EXCLUDED.updated_on,
    recruiter_note = EXCLUDED.recruiter_note, row_hash = EXCLUDED.row_hash, source = EXCLUDED.source,
    last_file_sha256 = EXCLUDED.last_file_sha256, synced_at = now()
WHERE s.row_hash <> EXCLUDED.row_hash
  AND (s.updated_on IS NULL OR (EXCLUDED.updated_on IS NOT NULL AND EXCLUDED.updated_on >= s.updated_on))
RETURNING (xmax = 0) AS inserted
"""

_COLUMNS = "offer_ref, status, status_code, status_label, position, updated_on, recruiter_note, source"


class LegacyAtsService:
    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        soap: SoapClient,
        exports: ExportSource,
        *,
        soap_breaker: CircuitBreaker | None = None,
        export_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.pool = pool
        self.soap = soap
        self.exports = exports
        self.soap_breaker = soap_breaker or CircuitBreaker("legacy ATS (SOAP)")
        self.export_breaker = export_breaker or CircuitBreaker("legacy ATS export server (SFTP)")

    # -- live status ---------------------------------------------------------------------------

    async def find_status(self, offer_ref: str) -> StatusAnswer:
        ref = normalize_ref(offer_ref)
        try:
            el = await call_with_retry(
                lambda: self.soap.call("PobierzStatusAplikacji", {"NR_OFERTY": ref}), self.soap_breaker
            )
        except LegacyUnavailableError as exc:
            cached = await self.cached_status(ref)
            if cached is None:
                raise
            as_of = f" recorded {cached.as_of:%Y-%m-%d %H:%M} UTC" if cached.as_of else ""
            return cached.model_copy(
                update={"warning": f"{exc} — showing the last nightly export{as_of}; it may be out of date"}
            )
        app = el.find("{urn:legacy-ats:rekrutacja:v1}StatusAplikacji")
        if app is None:
            raise LegacyDataError("the SOAP response has no StatusAplikacji element")
        return StatusAnswer(status=to_status(soap_record(app), "soap"), live=True)

    async def cached_status(self, ref: str) -> StatusAnswer | None:
        """The status from the last imported export (``live=False``), or None when no export had this offer."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {_COLUMNS}, synced_at FROM legacy_ats_statuses WHERE offer_ref = %s", (ref,)
            )
            row = await cur.fetchone()
        if row is None:
            return None
        data = dict(row)
        synced_at: datetime = data.pop("synced_at")
        return StatusAnswer(
            status=LegacyApplicationStatus.model_validate(data), live=False, as_of=synced_at.astimezone(UTC)
        )

    # -- nightly export ------------------------------------------------------------------------

    async def import_csv(self, path: str, actor: Actor = "agent") -> ImportReport:
        data = await call_with_retry(lambda: self.exports.read(path), self.export_breaker)
        sha = hashlib.sha256(data).hexdigest()
        previous = await self._previous_import(sha, path)
        if previous is not None:
            return previous
        items, rejected, duplicates = map_rows(read_rows(data))
        try:
            return await self._import(sha, path, items, rejected, duplicates, actor)
        except _ImportedMeanwhile:  # the same file was imported concurrently: report that import
            previous = await self._previous_import(sha, path)
            assert previous is not None
            return previous

    async def _import(
        self,
        sha: str,
        path: str,
        items: dict[str, LegacyApplicationStatus],
        rejected: list[RejectedRow],
        duplicates: int,
        actor: Actor,
    ) -> ImportReport:
        inserted = updated = 0
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "INSERT INTO legacy_ats_imports (file_sha256, path, source, rows_total, inserted, updated, "
                "unchanged, rejected) VALUES (%s, %s, %s, 0, 0, 0, 0, 0) "
                "ON CONFLICT (file_sha256) DO NOTHING RETURNING 1",
                (sha, path, self.exports.describe()),
            )
            if await cur.fetchone() is None:
                raise _ImportedMeanwhile
            # a fixed order: two imports touching the same offers lock rows in the same sequence (no deadlock)
            for item in sorted(items.values(), key=lambda i: i.offer_ref):
                cur = await conn.execute(
                    _UPSERT,
                    (
                        item.offer_ref,
                        item.status,
                        item.status_code,
                        item.status_label,
                        item.position,
                        item.updated_on,
                        item.recruiter_note,
                        row_hash(item),
                        item.source,
                        sha,
                    ),
                )
                row = await cur.fetchone()
                if row is not None:  # no row: unchanged, or older than what is stored
                    inserted += bool(row["inserted"])
                    updated += not row["inserted"]
            report = ImportReport(
                path=path,
                file_sha256=sha,
                already_imported=False,
                rows=len(items) + len(rejected) + duplicates,
                inserted=inserted,
                updated=updated,
                unchanged=len(items) - inserted - updated,
                duplicates=duplicates,
                rejected=len(rejected),
                rejected_rows=rejected[:MAX_REPORTED_REJECTS],
            )
            await conn.execute(
                "UPDATE legacy_ats_imports SET rows_total = %s, inserted = %s, updated = %s, unchanged = %s, "
                "rejected = %s, rejected_rows = %s::jsonb WHERE file_sha256 = %s",
                (
                    report.rows,
                    report.inserted,
                    report.updated,
                    report.unchanged,
                    report.rejected,
                    json.dumps([r.model_dump() for r in report.rejected_rows]),
                    sha,
                ),
            )
            await record(
                conn,
                AuditEntry(
                    actor=actor,
                    action="legacy_ats.imported",
                    entity="legacy_import",
                    entity_id=sha[:16],
                    details={
                        "path": path[:200],
                        "rows": report.rows,
                        "inserted": inserted,
                        "updated": updated,
                        "rejected": report.rejected,
                    },
                ),
            )
        return report

    async def _previous_import(self, sha: str, path: str) -> ImportReport | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT rows_total, rejected, rejected_rows FROM legacy_ats_imports WHERE file_sha256 = %s",
                (sha,),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        total, rejected, rejected_rows = row["rows_total"], row["rejected"], row["rejected_rows"]
        return ImportReport(
            path=path,
            file_sha256=sha,
            already_imported=True,
            rows=total,
            inserted=0,
            updated=0,
            unchanged=total - rejected,
            rejected=rejected,
            rejected_rows=[RejectedRow.model_validate(r) for r in rejected_rows or []],
        )
