"""GraphRAG retrieval: skill -> entities -> paths to projects/achievements -> evidence chunks.

``graph_search`` answers "did the candidate use X, where, with what result?" and, when they did not,
"what closely related skill did they use instead?" (transferable). Traversals are recursive CTEs over
``kg_relations``; results are fused with plain hybrid search through RRF, and every result carries the
chunk ids that ground it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from agentkit.llm.embeddings import Embedder
from app.models.schemas import GraphPath
from kg.repository import KGRepository, ProfileRepository
from kg.taxonomy import Taxonomy, norm
from retrieval.hybrid import hybrid_search, rrf

MatchType = Literal["direct", "transferable", "none"]
SKILL_TYPES = ("Skill", "Technology")
# Edges a traversal may follow from a skill to its evidence. Similarity/taxonomy edges are excluded:
# walking Kubernetes -RELATED_TO- Docker -USED_IN- X must not make X evidence of Kubernetes.
WALK_RELATIONS = ("USED_IN", "DEMONSTRATES", "PART_OF", "HAD_ROLE", "WORKED_AT")
TARGET_TYPES = ("Project", "Achievement", "Role")


class EntityOut(BaseModel):
    id: str
    name: str
    type: str
    via: str | None = Field(default=None, description="How it relates to the requested skill (transferable).")


class PathOut(GraphPath):
    rendered: str = ""


class ChunkRef(BaseModel):
    chunk_id: str
    doc_title: str
    heading: str
    text: str
    score: float


class GraphSearchResult(BaseModel):
    skill: str
    canonical: str | None
    match_type: MatchType
    matched: list[EntityOut] = Field(default_factory=list)
    related: list[EntityOut] = Field(default_factory=list)
    paths: list[PathOut] = Field(default_factory=list)
    hits: list[ChunkRef] = Field(default_factory=list)
    chunk_ids: list[str] = Field(default_factory=list)
    explanation: str = ""


class CommunityOut(BaseModel):
    id: int
    title: str
    summary: str
    score: float
    top_entities: list[str]


class GlobalSearchResult(BaseModel):
    question: str
    communities: list[CommunityOut]
    chunk_ids: list[str]


class CanonicalName(BaseModel):
    name: str
    canonical: str | None
    parent: str | None
    in_profile: bool


@dataclass
class _Walk:
    start: str
    nodes: list[str]
    rels: list[str]
    evidence: list[str]
    target_type: str


async def load_taxonomy_from_db(pool: AsyncConnectionPool[Any]) -> Taxonomy:
    return Taxonomy.from_rows(await KGRepository(pool).taxonomy_rows())


async def _skill_entities(pool: AsyncConnectionPool[Any], names: Sequence[str]) -> list[dict[str, Any]]:
    if not names:
        return []
    lowered = [norm(n) for n in names]
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT id::text AS id, name, type, canonical_name, evidence_chunk_ids::text[] AS evidence
               FROM kg_entities
               WHERE type = ANY(%s) AND (lower(canonical_name) = ANY(%s)
                     OR EXISTS (SELECT 1 FROM unnest(aliases) a WHERE lower(a) = ANY(%s)))""",
            (list(SKILL_TYPES), lowered, lowered),
        )
        return list(await cur.fetchall())


async def _nearest_skill(
    pool: AsyncConnectionPool[Any], embedder: Embedder, text: str
) -> tuple[dict[str, Any], float] | None:
    vec = await embedder.embed_query(text)
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT id::text AS id, name, type, canonical_name, evidence_chunk_ids::text[] AS evidence,
                      1 - (embedding <=> %s) AS sim
               FROM kg_entities WHERE type = ANY(%s) AND embedding_model = %s
               ORDER BY embedding <=> %s LIMIT 1""",
            (vec, list(SKILL_TYPES), embedder.model_id, vec),
        )
        row = await cur.fetchone()
    return (row, float(row["sim"])) if row else None


_WALK_SQL = """
WITH RECURSIVE walk(entity_id, depth, path_ids, path_rels, evidence) AS (
    SELECT e.id, 0, ARRAY[e.id], ARRAY[]::text[], ARRAY[]::uuid[]
    FROM kg_entities e WHERE e.id = ANY(%(start)s::uuid[])
  UNION ALL
    SELECT nxt.id, w.depth + 1, w.path_ids || nxt.id,
           w.path_rels || (CASE WHEN r.src = w.entity_id THEN r.type ELSE '<-' || r.type END),
           w.evidence || r.evidence_chunk_ids
    FROM walk w
    JOIN kg_relations r ON (r.src = w.entity_id OR r.dst = w.entity_id) AND r.type = ANY(%(rels)s)
    CROSS JOIN LATERAL (SELECT CASE WHEN r.src = w.entity_id THEN r.dst ELSE r.src END AS id) nxt
    WHERE w.depth < %(hops)s AND NOT nxt.id = ANY(w.path_ids)
)
SELECT w.depth, w.path_ids::text[] AS path_ids, w.path_rels, w.evidence::text[] AS evidence,
       e.type AS target_type
FROM walk w JOIN kg_entities e ON e.id = w.entity_id
WHERE w.depth > 0 AND e.type = ANY(%(targets)s)
ORDER BY w.depth, array_length(w.evidence, 1) DESC
LIMIT 200
"""


async def _walk(pool: AsyncConnectionPool[Any], start_ids: list[str], hops: int) -> list[_Walk]:
    if not start_ids:
        return []
    async with pool.connection() as conn:
        cur = await conn.execute(
            _WALK_SQL,
            {"start": start_ids, "rels": list(WALK_RELATIONS), "hops": hops, "targets": list(TARGET_TYPES)},
        )
        rows = list(await cur.fetchall())
        ids = {i for r in rows for i in r["path_ids"]}
        cur = await conn.execute(
            "SELECT id::text AS id, name FROM kg_entities WHERE id = ANY(%s::uuid[])", (list(ids),)
        )
        names = {r["id"]: r["name"] for r in await cur.fetchall()}
    return [
        _Walk(
            start=r["path_ids"][0],
            nodes=[names[i] for i in r["path_ids"]],
            rels=list(r["path_rels"]),
            evidence=list(dict.fromkeys(r["evidence"])),
            target_type=r["target_type"],
        )
        for r in rows
    ]


def _best_paths(walks: list[_Walk], limit: int) -> list[_Walk]:
    """Prefer short paths and diverse endpoints: one path per (start, end node)."""
    seen: set[tuple[str, str]] = set()
    out: list[_Walk] = []
    for w in sorted(walks, key=lambda w: (len(w.rels), w.target_type != "Project", -len(w.evidence))):
        key = (w.start, w.nodes[-1])
        if key in seen:
            continue
        seen.add(key)
        out.append(w)
        if len(out) >= limit:
            break
    return out


async def graph_search(
    pool: AsyncConnectionPool[Any], embedder: Embedder, skill: str, hops: int = 2, k: int = 8
) -> GraphSearchResult:
    hops = max(1, min(hops, 3))
    taxonomy = await load_taxonomy_from_db(pool)
    canonical = taxonomy.resolve_name(skill)
    name = canonical or skill.strip()

    # 1. direct: the skill itself, or something more specific (requirement "Cloud", candidate has AWS)
    descendants = _descendants(taxonomy, name)
    matched = await _skill_entities(pool, [name, skill, *descendants])
    via_similarity: str | None = None
    if not matched and canonical is None:
        near = await _nearest_skill(pool, embedder, skill)
        if near and near[1] >= 0.9:
            matched = [near[0]]
            via_similarity = f"name similarity {near[1]:.2f}"

    related: list[dict[str, Any]] = []
    relation_of: dict[str, tuple[str, float]] = {}
    if not matched:
        # 2. transferable: parent / children / siblings in the taxonomy, then nearest by embedding
        for rel_name, rel_type, weight in taxonomy.related(name):
            for ent in await _skill_entities(pool, [rel_name]):
                if ent["id"] not in relation_of:
                    related.append(ent)
                    relation_of[ent["id"]] = (rel_type, weight)
        if not related:
            near = await _nearest_skill(pool, embedder, skill)
            if near and near[1] >= 0.8:
                related.append(near[0])
                relation_of[near[0]["id"]] = ("RELATED_TO", near[1])

    match_type: MatchType = "direct" if matched else ("transferable" if related else "none")
    lexical: list[str] = []
    if match_type == "none" and canonical is None:
        # Not a taxonomy skill and not in the graph: a literal mention in the profile text still counts
        # ("OCR", "Git"), but only as a whole word - not "GitHub" for "Git".
        pattern = re.compile(rf"(?<![\w/+#.-]){re.escape(skill.strip())}(?![\w/+#-])", re.IGNORECASE)
        for hit in await hybrid_search(pool, embedder, skill, k=k):
            if pattern.search(f"{hit.heading}\n{hit.text}"):
                lexical.append(hit.chunk_id)
        if lexical:
            match_type = "direct"
    starts = matched or sorted(related, key=lambda e: -relation_of[e["id"]][1])
    walks = _best_paths(await _walk(pool, [e["id"] for e in starts], hops), limit=k)
    projects = sorted({w.nodes[-1] for w in walks if w.target_type == "Project"})

    paths: list[PathOut] = []
    for w in walks:
        nodes, rels = w.nodes, w.rels
        if match_type == "transferable":
            rel_type = relation_of.get(w.start, ("RELATED_TO", 0.0))[0]
            nodes, rels = [name, *nodes], [rel_type, *rels]
        gp = GraphPath(nodes=nodes, relations=rels, evidence_chunk_ids=w.evidence)
        paths.append(PathOut(**gp.model_dump(), rendered=gp.render()))

    # 3. evidence: chunks on the paths + the entities' own provenance, fused with hybrid search
    graph_ranked: list[str] = []
    for p in paths:
        graph_ranked += [c for c in p.evidence_chunk_ids if c not in graph_ranked]
    for e in starts:
        graph_ranked += [c for c in e["evidence"] if c not in graph_ranked]
    graph_ranked += [c for c in lexical if c not in graph_ranked]
    hybrid = await hybrid_search(
        pool, embedder, skill if not related else f"{skill} {starts[0]['name']}", k=k
    )
    fused = rrf({"graph": graph_ranked, "hybrid": [h.chunk_id for h in hybrid]})
    # When the graph says "none", plain text similarity is not evidence of the skill; keep only graph chunks.
    ranked = [
        c
        for c, _ in sorted(fused.items(), key=lambda kv: -kv[1])
        if match_type != "none" or c in graph_ranked
    ]
    chunks = await ProfileRepository(pool).get_chunks(ranked[:k])
    hits = [
        ChunkRef(
            chunk_id=c["chunk_id"],
            doc_title=c["doc_title"],
            heading=c["heading"],
            text=c["text"],
            score=round(fused[c["chunk_id"]], 6),
        )
        for c in chunks
    ]

    def ent_out(e: dict[str, Any], via: str | None = None) -> EntityOut:
        return EntityOut(id=e["id"], name=e["name"], type=e["type"], via=via)

    return GraphSearchResult(
        skill=skill,
        canonical=canonical,
        match_type=match_type,
        matched=[ent_out(e, via_similarity) for e in matched],
        related=[ent_out(e, relation_of[e["id"]][0]) for e in related],
        paths=paths,
        hits=hits,
        chunk_ids=[h.chunk_id for h in hits],
        explanation=(
            f"{name}: mentioned in the profile text (not in the knowledge graph)"
            if lexical
            else _explain(name, match_type, matched, related, relation_of, projects)
        ),
    )


def _descendants(taxonomy: Taxonomy, name: str) -> list[str]:
    out: list[str] = []
    frontier = taxonomy.children(name)
    while frontier:
        nxt: list[str] = []
        for c in frontier:
            if c not in out:
                out.append(c)
                nxt += taxonomy.children(c)
        frontier = nxt
    return out


def _explain(
    name: str,
    match_type: MatchType,
    matched: list[dict[str, Any]],
    related: list[dict[str, Any]],
    relation_of: dict[str, tuple[str, float]],
    projects: list[str],
) -> str:
    if match_type == "direct":
        used = ", ".join(e["name"] for e in matched)
        return f"{name}: profile evidence for {used}" + (
            f" (in {', '.join(projects[:4])})" if projects else ""
        )
    if match_type == "transferable":
        rel = ", ".join(f"{e['name']} ({relation_of[e['id']][0]})" for e in related[:3])
        return f"{name} not in the profile; related: {rel}" + (
            f", used in {', '.join(projects[:4])}" if projects else ""
        )
    return f"{name}: no evidence and no related skill in the profile"


async def explain_path(
    pool: AsyncConnectionPool[Any], from_entity: str, to_entity: str, max_depth: int = 4
) -> PathOut | None:
    """Shortest path between two entities (any relation, either direction) with the evidence on it."""
    taxonomy = await load_taxonomy_from_db(pool)

    async def ids_for(name: str) -> list[str]:
        cands = {norm(name), norm(taxonomy.canonical(name) or name)}
        async with pool.connection() as conn:
            cur = await conn.execute(
                """SELECT id::text AS id FROM kg_entities WHERE lower(name) = ANY(%s) OR lower(canonical_name) = ANY(%s)
                   OR EXISTS (SELECT 1 FROM unnest(aliases) a WHERE lower(a) = ANY(%s))""",
                (list(cands), list(cands), list(cands)),
            )
            return [r["id"] for r in await cur.fetchall()]

    src, dst = await ids_for(from_entity), await ids_for(to_entity)
    prefix: tuple[str, str] | None = None
    if not src:  # a skill the candidate lacks: start from its closest relative, as graph_search does
        for rel_name, rel_type, _ in taxonomy.related(from_entity):
            src = await ids_for(rel_name)
            if src:
                prefix = (taxonomy.canonical(from_entity) or from_entity, rel_type)
                break
    if not src or not dst:
        return None
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
WITH RECURSIVE walk(entity_id, depth, path_ids, path_rels, evidence) AS (
    SELECT e.id, 0, ARRAY[e.id], ARRAY[]::text[], ARRAY[]::uuid[] FROM kg_entities e WHERE e.id = ANY(%(src)s::uuid[])
  UNION ALL
    SELECT nxt.id, w.depth + 1, w.path_ids || nxt.id,
           w.path_rels || (CASE WHEN r.src = w.entity_id THEN r.type ELSE '<-' || r.type END),
           w.evidence || r.evidence_chunk_ids
    FROM walk w
    JOIN kg_relations r ON r.src = w.entity_id OR r.dst = w.entity_id
    CROSS JOIN LATERAL (SELECT CASE WHEN r.src = w.entity_id THEN r.dst ELSE r.src END AS id) nxt
    WHERE w.depth < %(max)s AND NOT nxt.id = ANY(w.path_ids)
      AND NOT w.entity_id = ANY(%(dst)s::uuid[])
)
SELECT path_ids::text[] AS path_ids, path_rels, evidence::text[] AS evidence FROM walk
WHERE entity_id = ANY(%(dst)s::uuid[]) ORDER BY depth LIMIT 1""",
            {"src": src, "dst": dst, "max": max_depth},
        )
        row = await cur.fetchone()
        if not row:
            return None
        cur = await conn.execute(
            "SELECT id::text AS id, name FROM kg_entities WHERE id = ANY(%s::uuid[])", (row["path_ids"],)
        )
        names = {r["id"]: r["name"] for r in await cur.fetchall()}
    nodes, rels = [names[i] for i in row["path_ids"]], list(row["path_rels"])
    if prefix:
        nodes, rels = [prefix[0], *nodes], [prefix[1], *rels]
    gp = GraphPath(nodes=nodes, relations=rels, evidence_chunk_ids=list(dict.fromkeys(row["evidence"])))
    return PathOut(**gp.model_dump(), rendered=gp.render())


async def global_search(
    pool: AsyncConnectionPool[Any], embedder: Embedder, question: str, k: int = 3
) -> GlobalSearchResult:
    """Profile-level questions ("what is my strongest area?") over community summaries."""
    vec = await embedder.embed_query(question)
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT c.id, c.title, c.summary, 1 - (c.embedding <=> %s) AS score,
                      (SELECT array_agg(e.name ORDER BY (e.type = 'Project') DESC, (e.type = 'Achievement'), cardinality(e.evidence_chunk_ids) DESC, e.name)
                       FROM kg_entities e WHERE e.id = ANY(c.entity_ids)) AS names,
                      (SELECT array_agg(DISTINCT ev::text) FROM kg_entities e, unnest(e.evidence_chunk_ids) ev
                       WHERE e.id = ANY(c.entity_ids)) AS chunk_ids
               FROM kg_communities c WHERE c.embedding_model = %s
               ORDER BY c.embedding <=> %s LIMIT %s""",
            (vec, embedder.model_id, vec, k),
        )
        rows = list(await cur.fetchall())
    chunk_ids: list[str] = []
    for r in rows:
        chunk_ids += [c for c in (r["chunk_ids"] or []) if c not in chunk_ids]
    return GlobalSearchResult(
        question=question,
        communities=[
            CommunityOut(
                id=r["id"],
                title=r["title"],
                summary=r["summary"],
                score=round(float(r["score"]), 4),
                top_entities=(r["names"] or [])[:8],
            )
            for r in rows
        ],
        chunk_ids=chunk_ids[:20],
    )


async def canonicalize(pool: AsyncConnectionPool[Any], names: Sequence[str]) -> list[CanonicalName]:
    taxonomy = await load_taxonomy_from_db(pool)
    out: list[CanonicalName] = []
    for n in names:
        canonical = taxonomy.resolve_name(n)
        present = bool(await _skill_entities(pool, [canonical or n]))
        out.append(
            CanonicalName(
                name=n, canonical=canonical, parent=taxonomy.parent(canonical or n), in_profile=present
            )
        )
    return out
