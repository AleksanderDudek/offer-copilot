"""SQL access for the profile knowledge base (documents, chunks) and the knowledge graph tables.

The interface is what the scripts and the ``profile-kb`` MCP server use; a different graph store
(e.g. Neo4j) would implement the same methods.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from kg.chunking import Chunk, Doc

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
                    """INSERT INTO chunks (id, doc_id, ord, heading, text, content_hash)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (id) DO UPDATE SET ord = EXCLUDED.ord
                       RETURNING (xmax = 0) AS inserted""",
                    (c.id, doc_id, c.ord, c.heading, c.text, c.content_hash),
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
