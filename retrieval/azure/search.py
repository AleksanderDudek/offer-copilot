"""Azure AI Search as the ranking backend of the profile search (specs/015 T5, T6, AC10–AC14; ADR 0019).

Postgres stays the system of record: the index holds a projection of the chunks (id, document id, heading, text,
embedding model, embedding) that every ingest syncs (:class:`AzureSearchIndex`). A search sends one hybrid request — the query as full text
and the local embedder's vector — and reads the returned ids back from Postgres, so every hit's text and provenance
are the ones the knowledge graph cites; an id Postgres no longer has is dropped. When the service fails (timeout,
throttling, 5xx) the Postgres retriever answers instead.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder
from kg.repository import ProfileRepository
from retrieval.azure.common import credential_for_async, describe, require_sdk
from retrieval.azure.settings import get_azure_settings
from retrieval.config import RetrievalConfig
from retrieval.hybrid import ChunkHit
from retrieval.retriever import Reranker, Retriever, candidate_count, rerank_hits

if TYPE_CHECKING:
    from retrieval.azure.settings import AzureSettings

log = logging.getLogger(__name__)

VECTOR_FIELD = "embedding"
SEARCH_TIMEOUT_S = 10.0  # the whole request, retries included; then Postgres answers
RETRIES = 2  # the SDK's retry policy (429 and 5xx); its default (10) outlasts any useful wait
BATCH = 1000  # documents per indexing request (the service's limit)
SYNC_LOCK = 0x0FFE_C0DE_0015  # pg_advisory_lock key: one sync at a time across processes
PROFILE = "hnsw-cosine"


def odata_quote(value: str) -> str:
    """A string literal for an OData filter: single quotes doubled."""
    return "'" + value.replace("'", "''") + "'"


class AzureAISearchRetriever:
    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        embedder: Embedder,
        client: Any,
        config: RetrievalConfig,
        reranker: Reranker | None,
        fallback: Retriever,
        timeout_s: float = SEARCH_TIMEOUT_S,
        credential: Any = None,
    ) -> None:
        """``client``: an ``azure.search.documents.aio.SearchClient`` on the index (or a fake with ``search`` and
        ``close``); ``fallback``: the Postgres retriever."""
        self.repo = ProfileRepository(pool)
        self.embedder, self.client, self.config = embedder, client, config
        self.reranker, self.fallback, self.timeout_s = reranker, fallback, timeout_s
        self._credential = credential

    @classmethod
    def from_settings(
        cls,
        pool: AsyncConnectionPool[Any],
        embedder: Embedder,
        config: RetrievalConfig,
        s: AzureSettings,
        reranker: Reranker | None,
        fallback: Retriever,
    ) -> AzureAISearchRetriever:
        require_sdk("RETRIEVAL_BACKEND=azure_ai_search", "azure.search.documents.aio")
        from azure.search.documents.aio import SearchClient

        if not s.azure_search_endpoint:
            raise ValueError("AZURE_SEARCH_ENDPOINT is not set")
        timeout = int(s.azure_timeout_s)
        credential = credential_for_async(s.azure_search_api_key)
        client = SearchClient(
            s.azure_search_endpoint,
            config.azure_ai_search.index,
            credential,
            connection_timeout=timeout,
            read_timeout=timeout,
            retry_total=RETRIES,
        )
        return cls(pool, embedder, client, config, reranker, fallback, credential=credential)

    async def search(self, query: str, k: int | None = None) -> list[ChunkHit]:
        from azure.core.exceptions import AzureError

        k = k or self.config.search.k
        try:
            async with asyncio.timeout(self.timeout_s):
                ranked = await self._rank(query, candidate_count(self.config, k, self.reranker))
        except (AzureError, TimeoutError) as exc:
            log.warning("azure ai search failed, postgres answers", extra={"error": describe(exc)})
            return await self.fallback.search(query, k)
        rows = {r["chunk_id"]: r for r in await self.repo.get_chunks([cid for cid, _ in ranked])}
        hits = [
            ChunkHit(
                chunk_id=cid,
                doc_id=row["doc_id"],
                doc_title=row["doc_title"],
                doc_path=row["doc_path"],
                heading=row["heading"],
                text=row["text"],  # Postgres' text, whatever the index holds
                score=score,
                ranks={"azure": pos},
            )
            for pos, (cid, score) in enumerate(ranked, start=1)
            if (row := rows.get(cid)) is not None  # an id the index still has after a delete: dropped
        ]
        return await rerank_hits(self.reranker, query, hits, k)

    async def _rank(self, query: str, top: int) -> list[tuple[str, float]]:
        """``(chunk id, score)`` in the service's order: one hybrid request over full text and the vector."""
        from azure.search.documents.models import VectorizedQuery

        # the embedder returns a float32 array; the request body is JSON
        vector = [float(x) for x in await self.embedder.embed_query(query)]
        results = await self.client.search(
            search_text=query,
            vector_queries=[
                VectorizedQuery(
                    vector=vector, k_nearest_neighbors=self.config.search.candidates, fields=VECTOR_FIELD
                )
            ],
            filter=f"embedding_model eq {odata_quote(self.embedder.model_id)}",
            select=["id"],
            top=top,
        )
        return [(str(doc["id"]), float(doc["@search.score"])) async for doc in results]

    async def aclose(self) -> None:
        await self.client.close()
        if self._credential is not None and hasattr(self._credential, "close"):
            await self._credential.close()
        await self.fallback.aclose()


class SearchSyncError(RuntimeError):
    """Some documents were not indexed; the message counts them (no keys, no text)."""


@dataclass
class SearchSyncReport:
    index: str
    uploaded: int = 0
    deleted: int = 0
    synced_version: int | None = None  # None: not recorded as synced (an error, or a write landed meanwhile)
    error: str | None = None  # error type and HTTP status only

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def index_definition(name: str, dimensions: int) -> Any:
    """The index: the chunk id as key, the document id and embedding model filterable, heading and text searchable
    (``standard.lucene``: profile text mixes Polish and English), the vector with HNSW and cosine."""
    from azure.search.documents.indexes.models import (
        HnswAlgorithmConfiguration,
        HnswParameters,
        LexicalAnalyzerName,
        SearchableField,
        SearchField,
        SearchFieldDataType,
        SearchIndex,
        SimpleField,
        VectorSearch,
        VectorSearchAlgorithmMetric,
        VectorSearchProfile,
    )

    string = SearchFieldDataType.STRING
    lucene = LexicalAnalyzerName.STANDARD_LUCENE
    return SearchIndex(
        name=name,
        fields=[
            SimpleField(name="id", type=string, key=True),
            SimpleField(name="doc_id", type=string, filterable=True),
            SearchableField(name="heading", analyzer_name=lucene),
            SearchableField(name="text", analyzer_name=lucene),
            SimpleField(name="embedding_model", type=string, filterable=True),
            SearchField(
                name=VECTOR_FIELD,
                type=SearchFieldDataType.Collection(SearchFieldDataType.SINGLE),
                searchable=True,
                vector_search_dimensions=dimensions,
                vector_search_profile_name=PROFILE,
            ),
        ],
        vector_search=VectorSearch(
            algorithms=[
                HnswAlgorithmConfiguration(
                    name="hnsw", parameters=HnswParameters(metric=VectorSearchAlgorithmMetric.COSINE)
                )
            ],
            profiles=[VectorSearchProfile(name=PROFILE, algorithm_configuration_name="hnsw")],
        ),
    )


def _dimensions(index: Any) -> int | None:
    return next((f.vector_search_dimensions for f in index.fields or [] if f.name == VECTOR_FIELD), None)


class AzureSearchIndex:
    """The index as a projection of Postgres: :meth:`sync` makes it hold exactly the chunks embedded with the
    current model. Open it with ``async with`` (the clients close on exit)."""

    def __init__(self, index_client: Any, search_client: Any, name: str, credential: Any = None) -> None:
        """``index_client``: an aio ``SearchIndexClient``; ``search_client``: an aio ``SearchClient`` on ``name``."""
        self.index_client, self.search_client, self.name = index_client, search_client, name
        self._credential = credential

    @classmethod
    def from_settings(cls, config: RetrievalConfig, s: AzureSettings) -> AzureSearchIndex:
        require_sdk("RETRIEVAL_BACKEND=azure_ai_search", "azure.search.documents.aio")
        from azure.search.documents.aio import SearchClient
        from azure.search.documents.indexes.aio import SearchIndexClient

        if not s.azure_search_endpoint:
            raise ValueError("AZURE_SEARCH_ENDPOINT is not set")
        name = config.azure_ai_search.index
        timeout = int(s.azure_timeout_s)
        credential = credential_for_async(s.azure_search_api_key)
        opts: dict[str, Any] = {"connection_timeout": timeout, "read_timeout": timeout}
        return cls(
            SearchIndexClient(s.azure_search_endpoint, credential, **opts),
            SearchClient(s.azure_search_endpoint, name, credential, **opts),
            name,
            credential,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.search_client.close()
        await self.index_client.close()
        if self._credential is not None and hasattr(self._credential, "close"):
            await self._credential.close()

    async def ensure_index(self, dimensions: int) -> bool:
        """Create the index, or recreate it when its vector dimensions differ (a new embedder). True if created."""
        from azure.core.exceptions import ResourceNotFoundError

        try:
            existing = await self.index_client.get_index(self.name)
        except ResourceNotFoundError:
            existing = None
        if existing is not None and _dimensions(existing) == dimensions:
            return False
        if existing is not None:
            log.warning(
                "search index dimensions changed, recreating it",
                extra={"index": self.name, "dimensions": dimensions},
            )
            await self.index_client.delete_index(self.name)
        await self.index_client.create_index(index_definition(self.name, dimensions))
        return True

    async def _index_keys(self) -> set[str]:
        results = await self.search_client.search(search_text="*", select=["id"])
        return {str(doc["id"]) async for doc in results}

    async def _batches(self, op: str, documents: list[dict[str, Any]]) -> int:
        failed = 0
        for start in range(0, len(documents), BATCH):
            results = await getattr(self.search_client, op)(documents=documents[start : start + BATCH])
            failed += sum(1 for r in results if not r.succeeded)
        if failed:
            raise SearchSyncError(f"{failed} of {len(documents)} documents failed ({op})")
        return len(documents)

    async def sync(self, pool: AsyncConnectionPool[Any], embedder: Embedder) -> SearchSyncReport:
        """Under a Postgres advisory lock (one sync at a time, across processes): ensure the index, upload every
        chunk embedded with the current model, delete the keys Postgres no longer has, then record the version the
        upload was read at as synced, unless a write landed meanwhile."""
        report = SearchSyncReport(index=self.name)
        async with (
            pool.connection() as conn
        ):  # a session lock lives on one connection: the sync's queries use it
            await conn.execute("SELECT pg_advisory_lock(%s)", (SYNC_LOCK,))
            try:
                await self.ensure_index(len(await embedder.embed_query("dimension probe")))
                version, rows = await ProfileRepository.search_projection(conn, embedder.model_id)
                report.uploaded = await self._batches("merge_or_upload_documents", rows)
                stale = sorted(await self._index_keys() - {r["id"] for r in rows})
                report.deleted = await self._batches("delete_documents", [{"id": k} for k in stale])
                report.synced_version = await ProfileRepository.mark_search_synced(conn, version)
            finally:
                await conn.execute("SELECT pg_advisory_unlock(%s)", (SYNC_LOCK,))
        log.info("search index synced", extra=report.as_dict())
        return report


async def sync_index(
    pool: AsyncConnectionPool[Any],
    embedder: Embedder,
    config: RetrievalConfig,
    open_index: Callable[[], AzureSearchIndex] | None = None,
) -> SearchSyncReport:
    """One sync of the configured index. A service failure is reported, not raised: Postgres is consistent, the
    search keeps working (stale ids are dropped, new chunks are missing until the next sync), and ``/health`` says
    the index is behind."""
    from azure.core.exceptions import AzureError

    name = config.azure_ai_search.index
    opener = open_index or (lambda: AzureSearchIndex.from_settings(config, get_azure_settings()))
    try:
        async with opener() as index:
            return await index.sync(pool, embedder)
    except SearchSyncError as exc:
        error = f"SearchSyncError ({exc})"
    except (AzureError, TimeoutError) as exc:
        error = describe(exc)
    log.warning("search index not synced", extra={"index": name, "error": error})
    return SearchSyncReport(index=name, error=error)
