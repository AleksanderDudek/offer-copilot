"""profile-kb service: read-only retrieval over the candidate's knowledge base (no LLM calls)."""

from __future__ import annotations

from typing import Any

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from app.llm.embeddings import Embedder
from kg.repository import ProfileRepository
from kg.retrieval import hybrid_search


class ChunkOut(BaseModel):
    chunk_id: str
    doc_id: str
    doc_title: str
    heading: str
    text: str
    score: float = 0.0
    ranks: dict[str, int] = Field(default_factory=dict)


class SearchResult(BaseModel):
    query: str
    hits: list[ChunkOut]
    chunk_ids: list[str]


class DocumentInfo(BaseModel):
    id: str
    path: str
    title: str
    doc_type: str
    chunks: int


class DocumentOut(BaseModel):
    id: str
    path: str
    title: str
    doc_type: str
    content: str
    chunk_ids: list[str]


class ProfileKB:
    def __init__(self, pool: AsyncConnectionPool[Any], embedder: Embedder) -> None:
        self.pool = pool
        self.embedder = embedder
        self.repo = ProfileRepository(pool)

    async def search(self, query: str, k: int = 6) -> SearchResult:
        hits = await hybrid_search(self.pool, self.embedder, query, k=max(1, min(k, 20)))
        out = [ChunkOut(**h.as_dict()) for h in hits]
        return SearchResult(query=query, hits=out, chunk_ids=[h.chunk_id for h in out])

    async def list_documents(self) -> list[DocumentInfo]:
        return [
            DocumentInfo(**{k: r[k] for k in DocumentInfo.model_fields})
            for r in await self.repo.list_documents()
        ]

    async def get_document(self, doc_id: str) -> DocumentOut | None:
        row = await self.repo.get_document(doc_id)
        return DocumentOut(**row) if row else None
