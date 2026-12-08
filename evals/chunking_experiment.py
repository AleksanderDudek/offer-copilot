"""Chunking experiment: the same labelled queries against the profile indexed with each chunking strategy.

For every strategy a throw-away database is created on the Postgres server of ``TEST_DATABASE_URL`` (or
``DATABASE_URL``), the profile is ingested with that strategy, and ``PgHybridRetriever`` answers the queries in
``evals/retrieval/queries.yaml``. Metrics: hit@1/3/5 (a returned chunk contains the expected phrase), MRR@5,
chunk count, mean chunk length and ``ctx@3`` — the characters the top 3 results put into the prompt. Bigger
chunks contain more phrases, so hit rates must be read together with ``ctx@3`` (the context cost). No LLM, no
API key.

    uv run python evals/chunking_experiment.py                              # embeddings from models.yaml
    uv run python evals/chunking_experiment.py --embeddings hash:256 --max-chars 800
"""

from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import uuid
from pathlib import Path
from typing import Any

import psycopg
import yaml

from agentkit.llm.embeddings import Embedder, get_embedder
from app.config import ROOT
from app.db import apply_migrations, create_pool
from evals.common import save
from retrieval.config import ChunkingConfig, RetrievalConfig, get_retrieval_config
from retrieval.ingest import ingest_profile
from retrieval.retriever import PgHybridRetriever

QUERIES = ROOT / "evals" / "retrieval" / "queries.yaml"


def _server_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("set TEST_DATABASE_URL (a Postgres server with pgvector) to run the experiment")
    return url


def _with_db(url: str, name: str) -> str:
    base, _, _ = url.rpartition("/")
    return f"{base}/{name}"


async def evaluate(
    strategy: str, embedder: Embedder, profile: Path, queries: list[dict[str, str]], base: ChunkingConfig
) -> dict[str, Any]:
    server = _server_url()
    name = f"chunkexp_{strategy}_{uuid.uuid4().hex[:6]}"
    async with await psycopg.AsyncConnection.connect(server, autocommit=True) as conn:
        await conn.execute(f'CREATE DATABASE "{name}"')
    url = _with_db(server, name)
    try:
        await apply_migrations(url)
        pool = await create_pool(url, max_size=2)
        try:
            cfg = base.model_copy(update={"strategy": strategy})
            report = await ingest_profile(pool, profile, embedder, chunking=cfg)
            async with pool.connection() as c:
                cur = await c.execute("SELECT count(*) AS n, avg(length(text)) AS avg FROM chunks")
                stats = await cur.fetchone()
            retriever = PgHybridRetriever(pool, embedder, RetrievalConfig(chunking=cfg))
            ranks: list[int | None] = []
            misses: list[str] = []
            ctx: list[int] = []
            for q in queries:
                hits = await retriever.search(q["query"], k=5)
                ctx.append(sum(len(h.text) for h in hits[:3]))
                found = next(
                    (
                        i
                        for i, h in enumerate(hits, 1)
                        if q["expect"].casefold() in f"{h.heading}\n{h.text}".casefold()
                    ),
                    None,
                )
                ranks.append(found)
                if found is None:
                    misses.append(q["query"])
        finally:
            await pool.close()
    finally:
        async with await psycopg.AsyncConnection.connect(server, autocommit=True) as conn:
            await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    n = len(queries)
    assert stats is not None
    return {
        "strategy": strategy,
        "hit@1": sum(1 for r in ranks if r == 1) / n,
        "hit@3": sum(1 for r in ranks if r and r <= 3) / n,
        "hit@5": sum(1 for r in ranks if r) / n,
        "mrr@5": statistics.fmean(1 / r if r else 0.0 for r in ranks),
        "chunks": int(stats["n"]),
        "mean_chars": round(float(stats["avg"] or 0)),
        "ctx@3": round(statistics.fmean(ctx)),
        "ingest_errors": report.errors,
        "misses": misses,
    }


def table(rows: list[dict[str, Any]]) -> str:
    out = [
        "| strategy | hit@1 | hit@3 | hit@5 | MRR@5 | chunks | mean chars | ctx@3 (chars) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(
            f"| {r['strategy']} | {r['hit@1']:.2f} | {r['hit@3']:.2f} | {r['hit@5']:.2f} | {r['mrr@5']:.2f} "
            f"| {r['chunks']} | {r['mean_chars']} | {r['ctx@3']} |"
        )
    return "\n".join(out)


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--embeddings", help="embedding model id (default: models.yaml / EMBEDDINGS_MODEL)")
    ap.add_argument("--profile", type=Path, default=ROOT / "data" / "profile.example")
    ap.add_argument("--strategies", default="markdown_headers,fixed,semantic")
    ap.add_argument("--max-chars", type=int, help="override chunking.max_chars")
    args = ap.parse_args(argv)
    embedder = get_embedder(args.embeddings)
    queries = yaml.safe_load(QUERIES.read_text(encoding="utf-8"))["queries"]
    base = get_retrieval_config().chunking
    if args.max_chars:
        base = base.model_copy(update={"max_chars": args.max_chars})
    rows = [await evaluate(s, embedder, args.profile, queries, base) for s in args.strategies.split(",")]
    print(f"embeddings: {embedder.model_id} · max_chars: {base.max_chars} · queries: {len(queries)}\n")
    print(table(rows))
    for r in rows:
        if r["misses"]:
            print(f"\n{r['strategy']} misses: " + "; ".join(r["misses"]))
    meta = {"embeddings": embedder.model_id, "max_chars": base.max_chars, "queries": len(queries)}
    out = save("chunking", meta, {"rows": rows})
    print(f"\nsaved {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
