"""The candidate's profile: documents in the profile folder, deletion, and the re-index job (ingest + graph).

The folder stays the source of truth — ingest is incremental and drops documents whose file is gone — so adding
or removing a document is a file operation followed by a re-index. While no own profile exists the committed
demo profile is used; it is read-only here.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from psycopg_pool import AsyncConnectionPool

from agentkit.llm import BudgetExceededError, budget_scope
from agentkit.llm.embeddings import Embedder
from app.audit import AuditEntry, record, record_on
from app.config import PROFILE_EXTENSIONS, Settings
from app.services.errors import ConflictError, NotFoundError
from app.services.uploads import check_file, safe_filename

log = logging.getLogger(__name__)

Extractor = Literal["auto", "llm", "rules"]
# (pool, profile_dir, embedder) -> ingest report; (pool, embedder, taxonomy, extractor) -> graph report
IngestFn = Callable[[AsyncConnectionPool[Any], Path, Embedder], Awaitable[Any]]
GraphFn = Callable[[AsyncConnectionPool[Any], Embedder, Path, Extractor], Awaitable[Any]]

# Everything derived from the profile. Chunks and per-chunk extractions cascade from documents; graph rows cite
# chunk ids in arrays (no foreign key), so they are deleted explicitly.
_DERIVED = ("kg_relations", "kg_entities", "kg_communities", "kg_resolution_cache")


async def _default_ingest(pool: AsyncConnectionPool[Any], folder: Path, embedder: Embedder) -> Any:
    from retrieval.ingest import ingest_profile

    return await ingest_profile(pool, folder, embedder)


async def _default_graph(
    pool: AsyncConnectionPool[Any], embedder: Embedder, taxonomy: Path, extractor: Extractor
) -> Any:
    from kg.build import build_graph

    return await build_graph(pool, embedder, taxonomy, extractor=extractor)


def doc_ref(path: str) -> str:
    """How the audit log names a profile document: file names often carry the candidate's name, and audit rows
    outlive the document (and ``DELETE /profile``)."""
    return "doc_" + hashlib.sha256(path.encode()).hexdigest()[:16]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class ProfileService:
    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        settings: Settings,
        embedder: Callable[[], Embedder],
        *,
        ingest: IngestFn = _default_ingest,
        graph: GraphFn = _default_graph,
    ) -> None:
        self.pool = pool
        self.settings = settings
        self.embedder = embedder
        self._ingest = ingest
        self._graph = graph
        self._task: asyncio.Task[None] | None = None
        self._pending = False
        self._requested: Extractor | None = None
        self.progress: dict[str, Any] = {"status": "idle"}

    # ---- documents ---------------------------------------------------------------------------------

    @property
    def demo(self) -> bool:
        return self.settings.effective_profile_dir != self.settings.profile_dir

    async def documents(self) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT d.id::text AS id, d.path, d.title, d.doc_type, d.updated_at, count(c.id) AS chunks
                   FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
                   GROUP BY d.id ORDER BY d.path"""
            )
            rows = await cur.fetchall()
        return {
            "demo": self.demo,
            "folder": "demo profile (read-only)" if self.demo else "your profile",
            "documents": [{**r, "updated_at": r["updated_at"].isoformat()} for r in rows],
            "rebuild": self.progress,
        }

    async def add_document(self, filename: str, data: bytes, *, replace: bool = False) -> dict[str, Any]:
        name = safe_filename(filename)
        check_file(name, data, "profile", self.settings.upload_max_bytes)
        was_demo = self.demo
        folder = self.settings.profile_dir
        target = folder / name
        if target.exists() and not replace:
            raise ConflictError(f"{name!r} is already in your profile: send replace=true to overwrite it")

        def write() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(f".{target.name}.part")
            tmp.write_bytes(data)
            tmp.replace(target)

        existed = target.exists()
        await asyncio.to_thread(write)
        await record_on(
            self.pool,
            AuditEntry(
                actor="user",
                action="profile.document_replaced" if existed else "profile.document_added",
                entity="profile",
                entity_id=doc_ref(name),
                details={"size_bytes": len(data), "type": target.suffix.lstrip(".")},
            ),
        )
        self.rebuild()
        out: dict[str, Any] = {"document": name, "rebuild": self.progress}
        if was_demo:
            out["note"] = "Your own profile is in use now: the demo profile is no longer indexed."
        return out

    async def delete_document(self, doc_id: str) -> dict[str, Any]:
        if self.demo:
            raise ConflictError("the demo profile is read-only: upload your own documents first")
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT path FROM documents WHERE id::text = %s", (doc_id,))
            row = await cur.fetchone()
        if row is None:
            raise NotFoundError("no such profile document")
        folder = self.settings.profile_dir.resolve()
        target = (folder / row["path"]).resolve()
        if not target.is_relative_to(folder):  # paths come from our own index, but never trust a path blindly
            raise ConflictError("the document is not inside the profile folder")
        await asyncio.to_thread(target.unlink, True)
        await record_on(
            self.pool,
            AuditEntry(
                actor="user",
                action="profile.document_deleted",
                entity="profile",
                entity_id=doc_ref(row["path"]),
            ),
        )
        self.rebuild()
        return {"deleted": row["path"], "rebuild": self.progress}

    async def delete_profile(self) -> dict[str, Any]:
        """Every profile file and everything derived from it. Afterwards the demo profile is indexed again."""
        if self.demo:
            raise ConflictError("there is no own profile to delete (the demo profile is in use)")
        folder = self.settings.profile_dir

        def remove_files() -> int:
            files = [
                p
                for p in folder.rglob("*")  # ingest reads subfolders too
                if p.is_file() and p.suffix.lower() in PROFILE_EXTENSIONS
            ]
            for p in files:
                p.unlink()
            return len(files)

        await self._await_rebuild()  # do not race an ingest that is reading the folder
        files = await asyncio.to_thread(remove_files)
        counts: dict[str, int] = {"files": files}
        async with self.pool.connection() as conn, conn.transaction():
            for table in _DERIVED:
                cur = await conn.execute(f"DELETE FROM {table}")  # table names are constants above
                counts[table] = cur.rowcount
            cur = await conn.execute("DELETE FROM documents")
            counts["documents"] = cur.rowcount
            await record(
                conn,
                AuditEntry(actor="user", action="profile.deleted", entity="profile", details=counts),
            )
        self.rebuild()
        return {
            "deleted": counts,
            "rebuild": self.progress,
            "note": "Your profile is deleted. The demo profile is indexed again until you upload a document.",
        }

    # ---- re-index ------------------------------------------------------------------------------------

    def rebuild(self, extractor: Extractor | None = None) -> dict[str, Any]:
        """Start a re-index, or schedule one more pass if one is running (changes made meanwhile are picked up)."""
        if extractor:  # applies to the next pass (this one, or the pending one), then the default again
            self._requested = extractor
        if self._task and not self._task.done():
            self._pending = True
            self.progress["pending"] = True
            return self.progress
        self.progress = _starting()  # answer "running" now, not the previous result
        self._task = asyncio.create_task(self._run(), name="profile-rebuild")
        return self.progress

    async def _await_rebuild(self) -> None:
        while self._task and not self._task.done():
            self._pending = False
            await asyncio.shield(self._task)

    async def _run(self) -> None:
        first = True
        while True:
            self._pending = False
            if not first:
                self.progress = _starting()
            first = False
            extractor = self._requested or self.settings.profile_rebuild_extractor
            self._requested = None
            self.progress["extractor"] = extractor
            # LLM extraction spends tokens: every pass has its own ceiling (MAX_COST_PER_REBUILD_USD).
            with budget_scope(self.settings.max_cost_per_rebuild_usd) as budget:
                try:
                    embedder = self.embedder()
                    ingest = await self._ingest(self.pool, self.settings.effective_profile_dir, embedder)
                    self.progress.update(stage="graph", ingest=_as_dict(ingest))
                    graph = await self._graph(self.pool, embedder, self.settings.taxonomy_path, extractor)
                    self.progress.update(status="done", stage=None, graph=_as_dict(graph))
                except BudgetExceededError as exc:
                    log.warning("profile re-index stopped at its cost limit", extra={"error": str(exc)[:300]})
                    self.progress.update(
                        status="error",
                        error=f"stopped at the re-index cost limit (MAX_COST_PER_REBUILD_USD): {exc}"[:500],
                    )
                except Exception as exc:
                    log.exception("profile re-index failed")
                    self.progress.update(status="error", error=f"{type(exc).__name__}: {exc}"[:500])
                self.progress["cost_usd"] = round(budget.spent_usd, 4)
            self.progress["finished_at"] = _now()
            if not self._pending:
                return
            self.progress["pending"] = True

    async def close(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


def _starting() -> dict[str, Any]:
    return {"status": "running", "stage": "ingest", "started_at": _now(), "pending": False}


def _as_dict(report: Any) -> Any:
    return report.as_dict() if hasattr(report, "as_dict") else report
