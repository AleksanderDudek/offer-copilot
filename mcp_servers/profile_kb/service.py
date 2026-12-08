"""profile-kb service: read-only retrieval over the candidate's knowledge base (no LLM calls)."""

from __future__ import annotations

from typing import Any

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from agentkit.llm.embeddings import Embedder
from kg import graph_retrieval as gr
from kg.repository import KGRepository, ProfileRepository
from retrieval.retriever import Retriever, make_retriever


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
    def __init__(
        self, pool: AsyncConnectionPool[Any], embedder: Embedder, retriever: Retriever | None = None
    ) -> None:
        self.pool = pool
        self.embedder = embedder
        self.repo = ProfileRepository(pool)
        self.retriever = retriever or make_retriever(pool, embedder)

    async def search(self, query: str, k: int = 6) -> SearchResult:
        hits = await self.retriever.search(query, k=max(1, min(k, 20)))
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

    async def graph_search(self, skill: str, hops: int = 2, k: int = 8) -> gr.GraphSearchResult:
        return await gr.graph_search(self.pool, self.embedder, skill, hops=hops, k=max(1, min(k, 20)))

    async def explain_path(self, from_entity: str, to_entity: str) -> gr.PathOut | None:
        return await gr.explain_path(self.pool, from_entity, to_entity)

    async def global_search(self, question: str, k: int = 3) -> gr.GlobalSearchResult:
        return await gr.global_search(self.pool, self.embedder, question, k=max(1, min(k, 10)))

    async def canonicalize(self, names: list[str]) -> list[gr.CanonicalName]:
        return await gr.canonicalize(self.pool, names[:100])

    async def stats(self) -> dict[str, Any]:
        out = await KGRepository(self.pool).stats()
        out["embeddings"] = await self.repo.embedding_status()
        out["embedding_model"] = self.embedder.model_id
        out["chunk_strategies"] = await self.repo.chunk_strategies()
        return out
