"""Azure AI Search as the ranking backend of the profile search (specs/015 T5, AC10–AC12, AC14; ADR 0019).

Postgres stays the system of record: the index holds a projection of the chunks (id, document id, heading, text,
embedding model, embedding) that the ingest syncs (T6). A search sends one hybrid request — the query as full text
and the local embedder's vector — and reads the returned ids back from Postgres, so every hit's text and provenance
are the ones the knowledge graph cites; an id Postgres no longer has is dropped. When the service fails (timeout,
throttling, 5xx) the Postgres retriever answers instead.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder
from kg.repository import ProfileRepository
from retrieval.azure.common import credential_for_async, describe, require_sdk
from retrieval.config import RetrievalConfig
from retrieval.hybrid import ChunkHit
from retrieval.retriever import Reranker, Retriever, candidate_count, rerank_hits

if TYPE_CHECKING:
    from retrieval.azure.settings import AzureSettings

log = logging.getLogger(__name__)

VECTOR_FIELD = "embedding"
SEARCH_TIMEOUT_S = 10.0  # the whole request, retries included; then Postgres answers
RETRIES = 2  # the SDK's retry policy (429 and 5xx); its default (10) outlasts any useful wait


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
