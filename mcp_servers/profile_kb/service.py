"""profile-kb service: read-only retrieval over the candidate's knowledge base (no LLM calls).

``search``, ``graph_search`` and ``global_search`` results are cached (ADR 0014) under the index version from
``kb_state`` (bumped by every write to the profile and graph tables, migration 006), read *before* the result is
computed: an entry is never older than its key. When the version moves, this server drops its older entries.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, ValidationError

from agentkit.cache import Cache, NullCache, cache_key
from agentkit.llm.embeddings import Embedder
from kg import graph_retrieval as gr
from kg.repository import KGRepository, ProfileRepository
from mcp_servers.common import mark_cache
from retrieval.config import get_retrieval_config
from retrieval.retriever import Retriever, make_retriever

NAMESPACE = "profile_kb"
CACHE_SCHEMA = 1  # bump when the shape or meaning of cached results changes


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
        self,
        pool: AsyncConnectionPool[Any],
        embedder: Embedder,
        retriever: Retriever | None = None,
        cache: Cache | None = None,
        ttl_s: int = 3600,
    ) -> None:
        self.pool = pool
        self.embedder = embedder
        self.repo = ProfileRepository(pool)
        self.retriever = retriever or make_retriever(pool, embedder)
        self.cache: Cache = cache if cache is not None else NullCache()  # an empty MemoryCache is falsy
        self.ttl_s = ttl_s
        # results depend on the embedding model and the retrieval settings too, not only on the data
        self._fingerprint = cache_key(
            CACHE_SCHEMA, embedder.model_id, get_retrieval_config().model_dump(mode="json")
        )[:16]
        self._seen_version: int | None = None

    async def index_version(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT version FROM kb_state")
            row = await cur.fetchone()
        return int(row["version"]) if row else 0

    async def _cached[M: BaseModel](
        self, tool: str, args: dict[str, Any], model: type[M], compute: Callable[[], Awaitable[M]]
    ) -> M:
        if isinstance(self.cache, NullCache):
            return await compute()
        version = await self.index_version()  # before computing: the data can only be newer than the key
        if self._seen_version is not None and version != self._seen_version:
            await self.cache.clear(f"{NAMESPACE}:")  # older entries are unreachable now: drop their text
        self._seen_version = version
        key = f"{NAMESPACE}:{version}:{cache_key(self._fingerprint, tool, args)}"
        cached = await self.cache.get(key)
        if cached is not None:
            try:
                result = model.model_validate(cached)
            except ValidationError:
                pass  # written by an older release: recompute below
            else:
                mark_cache("hit")
                return result
        result = await compute()
        await self.cache.set(key, result.model_dump(mode="json"), self.ttl_s)
        mark_cache("miss")
        return result

    async def search(self, query: str, k: int = 6) -> SearchResult:
        k = max(1, min(k, 20))

        async def compute() -> SearchResult:
            hits = await self.retriever.search(query, k=k)
            out = [ChunkOut(**h.as_dict()) for h in hits]
            return SearchResult(query=query, hits=out, chunk_ids=[h.chunk_id for h in out])

        return await self._cached("search", {"query": query, "k": k}, SearchResult, compute)

    async def list_documents(self) -> list[DocumentInfo]:
        return [
            DocumentInfo(**{k: r[k] for k in DocumentInfo.model_fields})
            for r in await self.repo.list_documents()
        ]

    async def get_document(self, doc_id: str) -> DocumentOut | None:
        row = await self.repo.get_document(doc_id)
        return DocumentOut(**row) if row else None

    async def graph_search(self, skill: str, hops: int = 2, k: int = 8) -> gr.GraphSearchResult:
        k = max(1, min(k, 20))
        return await self._cached(
            "graph_search",
            {"skill": skill, "hops": hops, "k": k},
            gr.GraphSearchResult,
            lambda: gr.graph_search(self.pool, self.embedder, skill, hops=hops, k=k),
        )

    async def explain_path(self, from_entity: str, to_entity: str) -> gr.PathOut | None:
        return await gr.explain_path(self.pool, from_entity, to_entity)

    async def global_search(self, question: str, k: int = 3) -> gr.GlobalSearchResult:
        k = max(1, min(k, 10))
        return await self._cached(
            "global_search",
            {"question": question, "k": k},
            gr.GlobalSearchResult,
            lambda: gr.global_search(self.pool, self.embedder, question, k=k),
        )

    async def canonicalize(self, names: list[str]) -> list[gr.CanonicalName]:
        return await gr.canonicalize(self.pool, names[:100])

    async def stats(self) -> dict[str, Any]:
        out = await KGRepository(self.pool).stats()
        out["embeddings"] = await self.repo.embedding_status()
        out["embedding_model"] = self.embedder.model_id
        out["chunk_strategies"] = await self.repo.chunk_strategies()
        return out
