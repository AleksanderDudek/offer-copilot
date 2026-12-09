"""Profile ingest: MD / TXT / PDF / DOCX files -> documents, chunks, embeddings. Idempotent and incremental.

Unchanged files keep their chunks (and embeddings and knowledge-graph provenance). A change of chunking strategy
re-chunks every document; files that cannot be parsed are reported in ``errors`` and skipped. With
``retrieval.backend: azure_ai_search`` every ingest then syncs the search index (``search_index`` in the report).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder
from agentkit.tracing import safe_extra
from kg.repository import ProfileRepository
from retrieval.chunking import chunk_document, scan_profile
from retrieval.config import ChunkingConfig, RetrievalConfig, get_retrieval_config

log = logging.getLogger(__name__)


@dataclass
class IngestReport:
    profile_dir: str
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    chunks_inserted: int = 0
    chunks_deleted: int = 0
    chunks_embedded: int = 0
    embedding_model: str = ""
    chunk_strategy: str = ""
    rechunked: bool = False
    errors: dict[str, str] = field(default_factory=dict)
    search_index: dict[str, Any] | None = None  # the Azure AI Search sync, when that backend is configured

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def ingest_profile(
    pool: AsyncConnectionPool[Any],
    profile_dir: Path,
    embedder: Embedder,
    *,
    reembed: bool = False,
    chunking: ChunkingConfig | None = None,
    search_index: Callable[[], Any] | None = None,
) -> IngestReport:
    """``search_index`` opens the Azure index (tests pass fakes); by default it is built from the settings."""
    cfg = chunking or get_retrieval_config().chunking
    repo = ProfileRepository(pool)
    scan = await asyncio.to_thread(scan_profile, profile_dir)  # parsing PDFs/DOCX is CPU work: off the loop
    report = IngestReport(
        profile_dir=str(profile_dir),
        embedding_model=embedder.model_id,
        chunk_strategy=cfg.strategy,
        errors=scan.errors,
    )
    indexed = set(await repo.chunk_strategies())
    report.rechunked = bool(indexed - {cfg.strategy})
    for doc in scan.docs:
        status = await repo.upsert_document(doc)
        setattr(report, status, getattr(report, status) + 1)
        if status != "unchanged" or report.rechunked:
            ins, dele = await repo.sync_chunks(doc.id, await chunk_document(doc, cfg, embedder))
            report.chunks_inserted += ins
            report.chunks_deleted += dele
    # a file that failed to parse keeps its previous version instead of being deleted
    report.removed = await repo.delete_documents_not_in([d.path for d in scan.docs] + list(scan.errors))

    todo = await repo.chunks_needing_embedding(embedder.model_id, force=reembed)
    for start in range(0, len(todo), 64):
        batch = todo[start : start + 64]
        texts = [f"{r['heading']}\n{r['text']}" if r["heading"] else r["text"] for r in batch]
        vectors = await embedder.embed_documents(texts)
        await repo.set_embeddings(
            [(r["id"], v) for r, v in zip(batch, vectors, strict=True)], embedder.model_id
        )
    report.chunks_embedded = len(todo)
    report.search_index = await sync_search_index(pool, embedder, open_index=search_index)
    log.info("profile ingested", extra=safe_extra(report.as_dict()))
    return report


async def sync_search_index(
    pool: AsyncConnectionPool[Any],
    embedder: Embedder,
    *,
    config: RetrievalConfig | None = None,
    open_index: Callable[[], Any] | None = None,
) -> dict[str, Any] | None:
    """Sync the external search index when ``retrieval.backend`` names one (None for ``pg``)."""
    cfg = config or get_retrieval_config()
    if cfg.backend != "azure_ai_search":
        return None
    from retrieval.azure.search import sync_index

    return (await sync_index(pool, embedder, cfg, open_index)).as_dict()


async def resync_search_index_if_behind(
    pool: AsyncConnectionPool[Any], embedder: Embedder, *, open_index: Callable[[], Any] | None = None
) -> dict[str, Any] | None:
    """The retention sweep's retry: sync when the index is behind the profile (a failed or interrupted sync)."""
    cfg = get_retrieval_config()
    if cfg.backend != "azure_ai_search":
        return None
    state = await ProfileRepository(pool).search_index_state()
    if state is None or (state[1] is not None and state[1] >= state[0]):
        return None
    return await sync_search_index(pool, embedder, config=cfg, open_index=open_index)
