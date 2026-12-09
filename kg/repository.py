"""SQL access for the profile knowledge base (documents, chunks) and the knowledge graph tables.

The interface is what the scripts and the ``profile-kb`` MCP server use; a different graph store
(e.g. Neo4j) would implement the same methods.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from retrieval.chunking import Chunk, Doc

Pool = AsyncConnectionPool[Any]


class ProfileRepository:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    # ---- documents -----------------------------------------------------------------------------

    async def upsert_document(self, doc: Doc) -> str:
        """Insert or update; returns ``added`` / ``updated`` / ``unchanged``."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT content_hash FROM documents WHERE id = %s", (doc.id,))
            row = await cur.fetchone()
            if row and row["content_hash"] == doc.content_hash:
                return "unchanged"
            await conn.execute(
                """INSERT INTO documents (id, path, title, doc_type, metadata, content, content_hash)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, doc_type = EXCLUDED.doc_type,
                     metadata = EXCLUDED.metadata, content = EXCLUDED.content,
                     content_hash = EXCLUDED.content_hash, updated_at = now()""",
                (
                    doc.id,
                    doc.path,
                    doc.title,
                    doc.doc_type,
                    Jsonb(_jsonable(doc.metadata)),
                    doc.content,
                    doc.content_hash,
                ),
            )
            return "updated" if row else "added"

    async def sync_chunks(self, doc_id: uuid.UUID, chunks: Sequence[Chunk]) -> tuple[int, int]:
        """Make the stored chunks of a document equal ``chunks``. Returns (inserted, deleted).

        Unchanged chunks keep their id (and their embedding and graph provenance)."""
        ids = [c.id for c in chunks]
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "DELETE FROM chunks WHERE doc_id = %s AND NOT (id = ANY(%s)) RETURNING id", (doc_id, ids)
            )
            deleted = len(await cur.fetchall())
            inserted = 0
            for c in chunks:
                cur = await conn.execute(
                    """INSERT INTO chunks (id, doc_id, ord, heading, text, content_hash, chunk_strategy)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO UPDATE SET ord = EXCLUDED.ord, chunk_strategy = EXCLUDED.chunk_strategy
                       RETURNING (xmax = 0) AS inserted""",
                    (c.id, doc_id, c.ord, c.heading, c.text, c.content_hash, c.strategy),
                )
                row = await cur.fetchone()
                inserted += 1 if row and row["inserted"] else 0
        return inserted, deleted

    async def delete_documents_not_in(self, paths: Iterable[str]) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "DELETE FROM documents WHERE NOT (path = ANY(%s)) RETURNING id", (list(paths),)
            )
            return len(await cur.fetchall())

    async def chunks_needing_embedding(self, model_id: str, force: bool = False) -> list[dict[str, Any]]:
        q = "SELECT id, heading, text FROM chunks"
        if not force:
            q += " WHERE embedding IS NULL OR embedding_model IS DISTINCT FROM %s"
        async with self.pool.connection() as conn:
            cur = await conn.execute(q + " ORDER BY doc_id, ord", () if force else (model_id,))
            return list(await cur.fetchall())

    async def set_embeddings(self, items: Sequence[tuple[uuid.UUID, Any]], model_id: str) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            for chunk_id, vec in items:
                await conn.execute(
                    "UPDATE chunks SET embedding = %s, embedding_model = %s WHERE id = %s",
                    (vec, model_id, chunk_id),
                )

    async def chunk_strategies(self) -> dict[str, int]:
        """Chunk counts per chunking strategy (more than one key, or a key other than the configured
        strategy, means the index is out of date)."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT chunk_strategy AS s, count(*) AS n FROM chunks GROUP BY 1")
            return {r["s"]: int(r["n"]) for r in await cur.fetchall()}

    async def embedding_status(self) -> dict[str, int]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT coalesce(embedding_model, '(none)') AS m, count(*) AS n FROM chunks GROUP BY 1"
            )
            return {r["m"]: int(r["n"]) for r in await cur.fetchall()}

    async def list_documents(self) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT d.id::text AS id, d.path, d.title, d.doc_type, d.updated_at,
                          count(c.id) AS chunks
                   FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
                   GROUP BY d.id ORDER BY d.path"""
            )
            return list(await cur.fetchall())

    async def get_document(self, doc_id_or_path: str) -> dict[str, Any] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT d.id::text AS id, d.path, d.title, d.doc_type, d.content,
                          coalesce(array_agg(c.id::text ORDER BY c.ord) FILTER (WHERE c.id IS NOT NULL), '{}') AS chunk_ids
                   FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
                   WHERE d.id::text = %s OR d.path = %s
                   GROUP BY d.id""",
                (doc_id_or_path, doc_id_or_path),
            )
            row: dict[str, Any] | None = await cur.fetchone()
            return row

    async def get_chunks(self, ids: Sequence[str | uuid.UUID]) -> list[dict[str, Any]]:
        if not ids:
            return []
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT c.id::text AS chunk_id, c.doc_id::text AS doc_id, d.title AS doc_title, d.path AS doc_path,
                          c.heading, c.text
                   FROM chunks c JOIN documents d ON d.id = c.doc_id
                   WHERE c.id = ANY(%s::uuid[])""",
                ([str(i) for i in ids],),
            )
            rows = {r["chunk_id"]: r for r in await cur.fetchall()}
        return [rows[str(i)] for i in ids if str(i) in rows]

    @staticmethod
    async def search_projection(
        conn: AsyncConnection[Any], embedding_model: str
    ) -> tuple[int, list[dict[str, Any]]]:
        """The chunks version and, from the same snapshot, every chunk embedded with ``embedding_model`` as an
        external search index stores it (id, document id, heading, text, model, vector). On the caller's
        connection: the index sync holds its advisory lock there."""
        async with conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur = await conn.execute("SELECT chunks_version FROM kb_state")
            row = await cur.fetchone()
            version = int(row["chunks_version"]) if row else 0
            cur = await conn.execute(
                """SELECT c.id::text AS id, c.doc_id::text AS doc_id, c.heading, c.text, c.embedding_model,
                          c.embedding
                   FROM chunks c WHERE c.embedding_model = %s AND c.embedding IS NOT NULL ORDER BY c.id""",
                (embedding_model,),
            )
            rows = [{**r, "embedding": r["embedding"].to_list()} for r in await cur.fetchall()]
        return version, rows

    @staticmethod
    async def mark_search_synced(conn: AsyncConnection[Any], chunks_version: int) -> int | None:
        """Record that the search index holds the chunks of ``chunks_version``, and bump the profile index version
        in the same statement (caches keyed by it then drop results ranked by the old index). Returns the synced
        chunks version, or None when documents or chunks changed since (the index is still behind)."""
        cur = await conn.execute(
            """UPDATE kb_state SET version = version + 1, changed_at = now(), search_synced_version = chunks_version
               WHERE chunks_version = %s RETURNING search_synced_version""",
            (chunks_version,),
        )
        row = await cur.fetchone()
        return int(row["search_synced_version"]) if row else None

    async def search_index_state(self) -> tuple[int, int | None] | None:
        """``(chunks_version, search_synced_version)``, or None without a ``kb_state`` row. The index is behind
        while the second is None or below the first; graph and taxonomy writes move neither (migration 009)."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT chunks_version, search_synced_version FROM kb_state")
            row = await cur.fetchone()
        if row is None:
            return None
        synced = row["search_synced_version"]
        return int(row["chunks_version"]), None if synced is None else int(synced)

    async def all_chunks(self) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT c.id::text AS chunk_id, c.content_hash, c.heading, c.text, d.path AS doc_path,
                          d.doc_type, d.title AS doc_title
                   FROM chunks c JOIN documents d ON d.id = c.doc_id ORDER BY d.path, c.ord"""
            )
            return list(await cur.fetchall())


def _jsonable(value: Any) -> Any:
    """YAML front matter may contain dates; JSONB wants strings."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class KGRepository:
    """Knowledge-graph tables. Materialisation replaces the graph atomically (one transaction)."""

    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    # ---- taxonomy ------------------------------------------------------------------------------

    async def seed_taxonomy(self, rows: Sequence[tuple[str, str, str | None]], source: str = "seed") -> int:
        async with self.pool.connection() as conn, conn.transaction():
            for alias, canonical, parent in rows:
                await conn.execute(
                    """INSERT INTO skill_taxonomy (alias, canonical, parent, source) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (alias) DO UPDATE SET canonical = EXCLUDED.canonical, parent = EXCLUDED.parent
                       WHERE skill_taxonomy.source = 'seed' OR EXCLUDED.source = 'seed'""",
                    (alias.casefold(), canonical, parent, source),
                )
        return len(rows)

    async def taxonomy_rows(self) -> list[tuple[str, str, str | None]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT alias, canonical, parent FROM skill_taxonomy")
            return [(r["alias"], r["canonical"], r["parent"]) for r in await cur.fetchall()]

    # ---- extraction cache ----------------------------------------------------------------------

    async def extractions(self) -> dict[str, dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT chunk_id::text AS chunk_id, content_hash, extractor, result FROM kg_extractions ORDER BY chunk_id"
            )
            return {r["chunk_id"]: r for r in await cur.fetchall()}

    async def save_extraction(
        self, chunk_id: str, content_hash: str, extractor: str, result: dict[str, Any]
    ) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                """INSERT INTO kg_extractions (chunk_id, content_hash, extractor, result) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (chunk_id) DO UPDATE SET content_hash = EXCLUDED.content_hash,
                     extractor = EXCLUDED.extractor, result = EXCLUDED.result, created_at = now()""",
                (chunk_id, content_hash, extractor, Jsonb(result)),
            )

    # ---- resolution cache ----------------------------------------------------------------------

    async def resolution(self, pair_key: str) -> tuple[bool, str | None] | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT same, canonical FROM kg_resolution_cache WHERE pair_key = %s", (pair_key,)
            )
            row = await cur.fetchone()
            return (bool(row["same"]), row["canonical"]) if row else None

    async def save_resolution(self, pair_key: str, same: bool, canonical: str | None) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                """INSERT INTO kg_resolution_cache (pair_key, same, canonical) VALUES (%s, %s, %s)
                   ON CONFLICT (pair_key) DO UPDATE SET same = EXCLUDED.same, canonical = EXCLUDED.canonical""",
                (pair_key, same, canonical),
            )

    # ---- graph ---------------------------------------------------------------------------------

    async def replace_graph(
        self,
        entities: Sequence[dict[str, Any]],
        relations: Sequence[dict[str, Any]],
        communities: Sequence[dict[str, Any]],
    ) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM kg_communities")
            await conn.execute("DELETE FROM kg_relations")
            await conn.execute("DELETE FROM kg_entities")
            for e in entities:
                await conn.execute(
                    """INSERT INTO kg_entities (id, type, name, canonical_name, aliases, description,
                         evidence_chunk_ids, embedding, embedding_model, community_id)
                       VALUES (%(id)s, %(type)s, %(name)s, %(canonical_name)s, %(aliases)s, %(description)s,
                         %(evidence_chunk_ids)s::uuid[], %(embedding)s, %(embedding_model)s, %(community_id)s)""",
                    e,
                )
            for r in relations:
                await conn.execute(
                    """INSERT INTO kg_relations (id, src, dst, type, weight, origin, evidence_chunk_ids)
                       VALUES (%(id)s, %(src)s, %(dst)s, %(type)s, %(weight)s, %(origin)s, %(evidence_chunk_ids)s::uuid[])""",
                    r,
                )
            for c in communities:
                await conn.execute(
                    """INSERT INTO kg_communities (id, level, title, summary, entity_ids, members_hash,
                         embedding, embedding_model)
                       VALUES (%(id)s, %(level)s, %(title)s, %(summary)s, %(entity_ids)s::uuid[], %(members_hash)s,
                         %(embedding)s, %(embedding_model)s)""",
                    c,
                )

    async def community_summaries(self) -> dict[str, tuple[str, str]]:
        """members_hash -> (title, summary), to reuse summaries of unchanged communities."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT members_hash, title, summary FROM kg_communities")
            return {r["members_hash"]: (r["title"], r["summary"]) for r in await cur.fetchall()}

    async def stats(self) -> dict[str, Any]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """SELECT (SELECT count(*) FROM kg_entities) AS entities,
                          (SELECT count(*) FROM kg_relations) AS relations,
                          (SELECT count(*) FROM kg_communities) AS communities,
                          (SELECT count(*) FROM skill_taxonomy) AS taxonomy,
                          (SELECT count(*) FROM kg_relations WHERE cardinality(evidence_chunk_ids) = 0) AS unsourced"""
            )
            row = await cur.fetchone()
            return dict(row) if row else {}
