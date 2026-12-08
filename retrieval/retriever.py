"""Retrievers behind one protocol: Postgres hybrid search (default), optional cross-encoder rerank.

``mcp-profile-kb`` builds its retriever with :func:`make_retriever` from ``config/retrieval.yaml``; an Azure AI
Search implementation plugs in behind the same :class:`Retriever` protocol (v3 stage 16).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any, Protocol

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder
from agentkit.settings import get_agentkit_settings
from retrieval.config import RetrievalConfig, get_retrieval_config
from retrieval.hybrid import ChunkHit, hybrid_search

log = logging.getLogger(__name__)


class Retriever(Protocol):
    async def search(self, query: str, k: int | None = None) -> list[ChunkHit]: ...


class Reranker(Protocol):
    name: str

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]: ...


class FastembedReranker:
    """Cross-encoder from fastembed (ONNX, CPU). The model is downloaded on first use and cached."""

    def __init__(self, model: str, cache_dir: str | None = None) -> None:
        self.name = f"fastembed:{model}"
        self._model_name, self._cache_dir = model, cache_dir
        self._model: Any = None
        self._lock = asyncio.Lock()

    async def _get(self) -> Any:
        async with self._lock:
            if self._model is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                self._model = await asyncio.to_thread(
                    TextCrossEncoder, model_name=self._model_name, cache_dir=self._cache_dir
                )
        return self._model

    async def scores(self, query: str, texts: Sequence[str]) -> list[float]:
        model = await self._get()
        return [float(s) for s in await asyncio.to_thread(lambda: list(model.rerank(query, list(texts))))]


class PgHybridRetriever:
    """Vector + full-text candidates fused with RRF; with a reranker, the fused candidates are re-scored and the
    best ``k`` returned (the RRF ranks stay in ``ranks`` for explainability)."""

    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        embedder: Embedder,
        config: RetrievalConfig | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        self.pool, self.embedder = pool, embedder
        self.config = config or get_retrieval_config()
        self.reranker = reranker

    async def search(self, query: str, k: int | None = None) -> list[ChunkHit]:
        s = self.config.search
        k = k or s.k
        pool_size = max(k, s.candidates) if self.reranker else k
        hits = await hybrid_search(
            self.pool, self.embedder, query, k=pool_size, candidates=s.candidates, rrf_k=s.rrf_k
        )
        if not self.reranker or len(hits) <= 1:
            return hits[:k]
        try:
            scores = await self.reranker.scores(query, [f"{h.heading}\n{h.text}" for h in hits])
        except Exception as exc:  # a broken reranker degrades to plain hybrid search
            log.warning("rerank failed, using fused ranking", extra={"error": repr(exc)[:200]})
            return hits[:k]
        ranked = sorted(zip(hits, scores, strict=True), key=lambda hs: hs[1], reverse=True)
        out = []
        for pos, (hit, score) in enumerate(ranked[:k], start=1):
            hit.ranks["rerank"] = pos
            hit.score = score
            out.append(hit)
        return out


def make_retriever(
    pool: AsyncConnectionPool[Any], embedder: Embedder, config: RetrievalConfig | None = None
) -> PgHybridRetriever:
    cfg = config or get_retrieval_config()
    cache = get_agentkit_settings().fastembed_cache_dir
    reranker = (
        FastembedReranker(cfg.rerank.model, str(cache) if cache else None) if cfg.rerank.enabled else None
    )
    return PgHybridRetriever(pool, embedder, cfg, reranker)
