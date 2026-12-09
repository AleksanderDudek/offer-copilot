"""Retention: the periodic sweep (finished runs, audit rows, orphaned offer uploads; and a search index sync that
failed earlier) and its loop.

The deletion primitives live in :mod:`app.retention`; this module decides when they run (``RETENTION_DAYS``,
``AUDIT_RETENTION_DAYS``, ``RETENTION_SWEEP_HOURS``; 0 keeps data forever).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from psycopg_pool import AsyncConnectionPool

from app import audit
from app.config import Settings
from app.retention import ThreadDeleter, sweep_runs
from app.services.uploads import UploadService

log = logging.getLogger(__name__)
# an upload no run uses is deleted once it is this old, whatever the day settings say
ORPHAN_UPLOAD_HOURS = 24


class RetentionService:
    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        checkpointer: ThreadDeleter,
        uploads: UploadService,
        settings: Settings,
        search_resync: Callable[[], Awaitable[dict[str, Any] | None]] | None = None,
    ) -> None:
        """``search_resync``: sync the Azure AI Search index when it is behind (None: nothing to do)."""
        self.pool = pool
        self.checkpointer = checkpointer
        self.uploads = uploads
        self.settings = settings
        self.search_resync = search_resync
        self._task: asyncio.Task[None] | None = None

    async def sweep(self) -> dict[str, Any]:
        s = self.settings
        out: dict[str, Any] = {"runs": 0, "audit_rows": 0, "uploads": 0}
        if s.retention_days > 0:
            out["runs"] = len(await sweep_runs(self.pool, self.checkpointer, s.retention_days))
        if s.audit_retention_days > 0:
            out["audit_rows"] = await audit.prune(self.pool, s.audit_retention_days)
        out["uploads"] = await self.uploads.sweep_orphans(older_than_hours=ORPHAN_UPLOAD_HOURS)
        if self.search_resync is not None and (synced := await self.search_resync()) is not None:
            out["search_index"] = synced
        if any(out.values()):
            log.info("retention sweep", extra=out)
        return out

    def start(self) -> None:
        if self.settings.retention_sweep_hours > 0:
            self._task = asyncio.create_task(self._loop(), name="retention-sweep")

    async def _loop(self) -> None:
        while True:
            try:
                await self.sweep()
            except Exception:
                log.exception("retention sweep failed")
            await asyncio.sleep(self.settings.retention_sweep_hours * 3600)

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
