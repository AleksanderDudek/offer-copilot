"""profile-kb service: read-only retrieval over the candidate's knowledge base (no LLM calls).

``search``, ``graph_search`` and ``global_search`` results are cached (ADR 0014) under the index version from
``kb_state`` (bumped by every write to the profile and graph tables, migration 006), read *before* the result is
computed: an entry is never older than its key. When the version moves, this server drops its older entries — on
the next call, and within ``watch_s`` seconds without one (the watcher), so a deleted document's text does not stay
in the cache. A result whose data changed while it was computed is dropped right after it is written.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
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
log = logging.getLogger("mcp_servers.profile_kb")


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
        self._watcher: asyncio.Task[None] | None = None

    async def index_version(self) -> int | None:
        """The index version, or None when ``kb_state`` has no row (then nothing is cached)."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT version FROM kb_state")
            row = await cur.fetchone()
        return int(row["version"]) if row else None

    async def sync_version(self) -> int | None:
        """Read the version; when it moved (or is unknown), drop this namespace. The version counts as seen only
        once the drop succeeded, so a drop missed during a Redis outage is retried."""
        version = await self.index_version()
        seen = self._seen_version
        if version is not None and seen is not None and version <= seen:
            return version  # unchanged, or a read that raced a newer one: nothing to drop
        # moved, unknown, or the first call (entries of an earlier process may still be in Redis)
        if await self.cache.clear(f"{NAMESPACE}:"):  # older entries are unreachable: drop their text
            self._seen_version = version
        return version

    def start_watcher(self, interval_s: float = 5.0) -> None:
        """Drop older entries within ``interval_s`` of a change even when no tool is called (a deleted profile)."""
        if self._watcher is None and not isinstance(self.cache, NullCache):
            self._watcher = asyncio.get_running_loop().create_task(self._watch(interval_s))

    async def _watch(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            try:
                await self.sync_version()
            except Exception as exc:  # a database blip: try again at the next tick
                log.warning("cache version check failed", extra={"error": repr(exc)[:200]})

    async def close(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._watcher
            self._watcher = None
        await self.retriever.aclose()

    async def _cached[M: BaseModel](
        self, tool: str, args: dict[str, Any], model: type[M], compute: Callable[[], Awaitable[M]]
    ) -> M:
        if isinstance(self.cache, NullCache):
            return await compute()
        version = await self.sync_version()  # before computing: the data can only be newer than the key
        if version is None:
            return await compute()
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
        if await self.index_version() != version:  # the data changed while computing (e.g. a delete): drop it
            await self.cache.clear(key)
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
        out["search_index"] = await self.search_index_status()
        return out

    async def search_index_status(self) -> str | None:
        """``ok`` | ``behind`` for an Azure AI Search index (behind: not synced since the last profile change),
        None on the Postgres backend."""
        if get_retrieval_config().backend != "azure_ai_search":
            return None
        state = await self.repo.search_index_state()
        if state is None:
            return None
        version, synced = state
        return "ok" if synced is not None and synced >= version else "behind"
