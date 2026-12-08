"""mcp-legacy-ats with Postgres: idempotent import, no roll-back by old exports, audit trail, SOAP fallback to
the last export, and the MCP tools end to end over stdio."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from app.audit import query
from mcp_servers.legacy_ats.exports import LocalExportSource
from mcp_servers.legacy_ats.mock_soap import create_app
from mcp_servers.legacy_ats.resilience import CircuitBreaker, LegacyUnavailableError
from mcp_servers.legacy_ats.service import LegacyAtsService
from mcp_servers.legacy_ats.soap import SoapClient

EXPORT_DIR = Path(__file__).resolve().parents[2] / "deploy" / "legacy" / "export"
SAMPLE = "aplikacje_20261207.csv"


def service(pool: AsyncConnectionPool[Any], export_dir: Path, *, soap_down: bool = False) -> LegacyAtsService:
    if soap_down:

        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")

        transport: httpx.AsyncBaseTransport = httpx.MockTransport(refuse)
    else:
        transport = httpx.ASGITransport(app=create_app(export_dir=export_dir))
    return LegacyAtsService(
        pool,
        SoapClient("http://legacy/ats", transport=transport),
        LocalExportSource(export_dir),
        soap_breaker=CircuitBreaker("legacy ATS (SOAP)", failure_threshold=1, reset_after_s=60),
    )


async def test_import_is_idempotent_and_audited(clean_db: AsyncConnectionPool[Any], tmp_path: Path) -> None:
    shutil.copy(EXPORT_DIR / SAMPLE, tmp_path / SAMPLE)
    svc = service(clean_db, tmp_path)
    first = await svc.import_csv(SAMPLE)
    assert (first.inserted, first.updated, first.unchanged, first.duplicates, first.rejected) == (
        4,
        0,
        0,
        1,
        3,
    )
    assert not first.already_imported and [r.line for r in first.rejected_rows] == [7, 8, 9]

    again = await svc.import_csv(SAMPLE)
    assert again.already_imported and (again.inserted, again.updated) == (0, 0)
    assert again.rejected == 3 and again.file_sha256 == first.file_sha256

    entries = await query(clean_db, entity="legacy_import")
    assert len(entries) == 1 and entries[0]["action"] == "legacy_ats.imported"
    assert entries[0]["details"]["inserted"] == 4
    assert "zespołem" not in str(entries[0]["details"])  # counts, never row content


async def test_newer_export_updates_older_cannot_roll_back(
    clean_db: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    head = "NR_OFERTY;KOD_STATUSU;DATA_ZMIANY\r\n"
    (tmp_path / "d1.csv").write_bytes(
        (head + "IT/1/2;ZGL;01.12.2026\r\nIT/1/3;ZGL;01.12.2026\r\n").encode("cp1250")
    )
    (tmp_path / "d2.csv").write_bytes(
        (head + "IT/1/2;ROZM;05.12.2026\r\nIT/1/3;ZGL;01.12.2026\r\n").encode("cp1250")
    )
    (tmp_path / "old.csv").write_bytes((head + "IT/1/2;ODRZ;20.11.2026\r\n").encode("cp1250"))
    svc = service(clean_db, tmp_path)
    await svc.import_csv("d1.csv")
    second = await svc.import_csv("d2.csv")
    assert (second.inserted, second.updated, second.unchanged) == (0, 1, 1)
    stale = await svc.import_csv("old.csv")
    assert (stale.updated, stale.unchanged) == (0, 1)
    cached = await svc.cached_status("IT/1/2")
    assert cached is not None and cached.status.status == "interview" and not cached.live


async def test_undated_row_cannot_roll_back_a_dated_status(
    clean_db: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    head = "NR_OFERTY;KOD_STATUSU;DATA_ZMIANY\r\n"
    (tmp_path / "dated.csv").write_bytes((head + "IT/1/2;ROZM;05.12.2026\r\n").encode("cp1250"))
    (tmp_path / "undated.csv").write_bytes((head + "IT/1/2;ZGL;\r\n").encode("cp1250"))
    (tmp_path / "older.csv").write_bytes((head + "IT/1/2;ODRZ;20.11.2026\r\n").encode("cp1250"))
    svc = service(clean_db, tmp_path)
    await svc.import_csv("dated.csv")
    assert (await svc.import_csv("undated.csv")).updated == 0
    assert (
        await svc.import_csv("older.csv")
    ).updated == 0  # the stored date survived, so this is still older
    cached = await svc.cached_status("IT/1/2")
    assert cached is not None and cached.status.status_code == "ROZM"


async def test_concurrent_imports_of_one_file_report_instead_of_failing(
    clean_db: AsyncConnectionPool[Any], tmp_path: Path
) -> None:
    shutil.copy(EXPORT_DIR / SAMPLE, tmp_path / SAMPLE)
    svc = service(clean_db, tmp_path)
    reports = await asyncio.gather(svc.import_csv(SAMPLE), svc.import_csv(SAMPLE))
    assert sorted(r.already_imported for r in reports) == [False, True]
    assert len(await query(clean_db, entity="legacy_import")) == 1


async def test_live_status_and_fallback_to_the_export(clean_db: AsyncConnectionPool[Any]) -> None:
    live = await service(clean_db, EXPORT_DIR).find_status("ds/2026/007")
    assert live.live and live.status.status == "offer" and live.status.source == "soap"

    down = service(clean_db, EXPORT_DIR, soap_down=True)
    with pytest.raises(LegacyUnavailableError):  # nothing imported yet: no fallback
        await down.find_status("IT/2026/114")
    await down.import_csv(SAMPLE)
    answer = await down.find_status("IT/2026/114")
    assert not answer.live and answer.status.source == "csv" and answer.as_of is not None
    assert "last nightly export recorded" in (answer.warning or "") and "out of date" in (
        answer.warning or ""
    )


async def test_mcp_tools_over_stdio(
    clean_db: AsyncConnectionPool[Any], migrated_url: str, tmp_path: Path
) -> None:
    """Contract: tool names and schemas, a successful import, and readable errors for an agent."""
    import os
    import sys

    from app.mcp_client import MCPToolGateway, ToolCallError

    shutil.copy(EXPORT_DIR / SAMPLE, tmp_path / SAMPLE)
    env = {
        **os.environ,
        "DATABASE_URL": migrated_url,
        "APPLY_MIGRATIONS": "false",
        "LOG_LEVEL": "WARNING",
        "LEGACY_ATS_SOAP_URL": "http://127.0.0.1:9/ats",  # nothing listens: the ATS is "down"
        "LEGACY_ATS_EXPORT_URL": tmp_path.as_uri(),
        "LEGACY_ATS_TIMEOUT_S": "2",
    }
    conns = {
        "legacy_ats": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "mcp_servers.legacy_ats.server"],
            "env": env,
        }
    }
    async with MCPToolGateway(conns) as gw:
        health = await gw.health()
        assert set(health["legacy_ats"]["tools"]) == {"find_candidate_status", "import_export_csv"}

        report = await gw.call("legacy_ats", "import_export_csv", {"path": SAMPLE})
        assert report["inserted"] == 4 and report["rejected"] == 3

        with pytest.raises(ToolCallError, match="relative to the export directory"):
            await gw.call("legacy_ats", "import_export_csv", {"path": "../etc/passwd.csv"})

        answer = await gw.call("legacy_ats", "find_candidate_status", {"offer_ref": "IT/2026/114"})
        assert answer["live"] is False and answer["status"]["status"] == "interview"

        with pytest.raises(ToolCallError, match="Try again in about"):
            await gw.call("legacy_ats", "find_candidate_status", {"offer_ref": "IT/2026/999"})
