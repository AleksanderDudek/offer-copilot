"""Hybrid retrieval over profile chunks: pgvector cosine + PostgreSQL full text, fused with RRF."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder

RRF_K = 60
_TOKEN = re.compile(r"\w+", re.UNICODE)


@dataclass
class ChunkHit:
    chunk_id: str
    doc_id: str
    doc_title: str
    doc_path: str
    heading: str
    text: str
    score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_id": self.doc_id,
            "doc_title": self.doc_title,
            "heading": self.heading,
            "text": self.text,
            "score": round(self.score, 6),
            "ranks": self.ranks,
        }


def rrf(rankings: Mapping[str, Sequence[str]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion: score(d) = sum over lists of 1 / (k + rank), rank starting at 1."""
    scores: dict[str, float] = {}
    for ranking in rankings.values():
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def tsquery_for(text: str) -> str | None:
    """OR of prefix terms ('mcp:* | server:*'); tokens are \\w+ only, so the string is injection-safe."""
    tokens = [t for t in _TOKEN.findall(text.casefold()) if len(t) > 1]
    if not tokens:
        return None
    return " | ".join(f"{t}:*" for t in dict.fromkeys(tokens))


_SELECT = """c.id::text AS chunk_id, c.doc_id::text AS doc_id, d.title AS doc_title, d.path AS doc_path,
             c.heading, c.text"""


async def vector_ranking(
    pool: AsyncConnectionPool[Any], embedder: Embedder, query: str, limit: int
) -> list[dict[str, Any]]:
    qvec = await embedder.embed_query(query)
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"""SELECT {_SELECT}, 1 - (c.embedding <=> %s) AS sim
                FROM chunks c JOIN documents d ON d.id = c.doc_id
                WHERE c.embedding_model = %s
                ORDER BY c.embedding <=> %s LIMIT %s""",
            (qvec, embedder.model_id, qvec, limit),
        )
        return list(await cur.fetchall())


async def text_ranking(pool: AsyncConnectionPool[Any], query: str, limit: int) -> list[dict[str, Any]]:
    tsq = tsquery_for(query)
    if tsq is None:
        return []
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"""SELECT {_SELECT}, ts_rank_cd(c.tsv, q) AS rank
                FROM chunks c JOIN documents d ON d.id = c.doc_id, to_tsquery('simple', %s) q
                WHERE c.tsv @@ q
                ORDER BY rank DESC LIMIT %s""",
            (tsq, limit),
        )
        return list(await cur.fetchall())


async def hybrid_search(
    pool: AsyncConnectionPool[Any],
    embedder: Embedder,
    query: str,
    k: int = 6,
    candidates: int = 20,
    rrf_k: int = RRF_K,
) -> list[ChunkHit]:
    vec = await vector_ranking(pool, embedder, query, candidates)
    txt = await text_ranking(pool, query, candidates)
    rows: dict[str, dict[str, Any]] = {r["chunk_id"]: r for r in (*vec, *txt)}
    rankings = {"vector": [r["chunk_id"] for r in vec], "text": [r["chunk_id"] for r in txt]}
    fused = rrf(rankings, k=rrf_k)
    hits: list[ChunkHit] = []
    for chunk_id, score in sorted(fused.items(), key=lambda kv: kv[1], reverse=True)[:k]:
        r = rows[chunk_id]
        ranks = {name: lst.index(chunk_id) + 1 for name, lst in rankings.items() if chunk_id in lst}
        hits.append(
            ChunkHit(
                chunk_id=chunk_id,
                doc_id=r["doc_id"],
                doc_title=r["doc_title"],
                doc_path=r["doc_path"],
                heading=r["heading"],
                text=r["text"],
                score=score,
                ranks=ranks,
            )
        )
    return hits
