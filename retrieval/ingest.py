"""Profile ingest: markdown files -> documents, chunks, embeddings. Idempotent and incremental."""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder
from agentkit.tracing import safe_extra
from kg.repository import ProfileRepository
from retrieval.chunking import chunk_doc, load_profile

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

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def ingest_profile(
    pool: AsyncConnectionPool[Any], profile_dir: Path, embedder: Embedder, *, reembed: bool = False
) -> IngestReport:
    repo = ProfileRepository(pool)
    docs = load_profile(profile_dir)
    report = IngestReport(profile_dir=str(profile_dir), embedding_model=embedder.model_id)
    for doc in docs:
        status = await repo.upsert_document(doc)
        setattr(report, status, getattr(report, status) + 1)
        if status != "unchanged":
            ins, dele = await repo.sync_chunks(doc.id, chunk_doc(doc))
            report.chunks_inserted += ins
            report.chunks_deleted += dele
    report.removed = await repo.delete_documents_not_in([d.path for d in docs])

    todo = await repo.chunks_needing_embedding(embedder.model_id, force=reembed)
    for start in range(0, len(todo), 64):
        batch = todo[start : start + 64]
        texts = [f"{r['heading']}\n{r['text']}" if r["heading"] else r["text"] for r in batch]
        vectors = await embedder.embed_documents(texts)
        await repo.set_embeddings(
            [(r["id"], v) for r, v in zip(batch, vectors, strict=True)], embedder.model_id
        )
    report.chunks_embedded = len(todo)
    log.info("profile ingested", extra=safe_extra(report.as_dict()))
    return report
