"""Knowledge-graph build pipeline (run after ingest): extract -> resolve -> relate -> communities.

Idempotent: per-chunk extractions are cached by content hash and extractor, so only new or changed
chunks cost LLM calls; entity-resolution verdicts and community summaries are cached too. The graph
itself is re-materialised in one transaction from the cached extractions, so readers never see a
half-built graph.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from langchain_core.messages import HumanMessage, SystemMessage
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import Embedder
from agentkit.llm.structured import get_structured, get_text
from agentkit.prompts import load_prompt
from agentkit.tracing import safe_extra
from app.guardrails.pii import pii_scope
from app.models.schemas import UsageRecord
from kg import communities as comm
from kg.extract import ChunkInput, Extractor, LLMExtractor, RuleExtractor
from kg.repository import KGRepository, ProfileRepository
from kg.resolve import Decide, Entity, Relation, resolve
from kg.schema import ExtractionResult, ResolutionDecision
from kg.taxonomy import Taxonomy, load_taxonomy, norm

log = logging.getLogger(__name__)

ExtractorKind = Literal["auto", "llm", "rules"]


@dataclass
class BuildReport:
    extractor: str = ""
    chunks: int = 0
    extracted: int = 0
    cached: int = 0
    entities: int = 0
    relations: int = 0
    communities: int = 0
    llm_decisions: int = 0
    merged_by_taxonomy: int = 0
    merged_by_similarity: int = 0
    dropped_relations: int = 0
    derived_relations: int = 0
    cost_usd: float = 0.0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _usage_cost(usage: list[UsageRecord]) -> float:
    return sum(u.cost_usd for u in usage)


def llm_decider(repo: KGRepository, usage: list[UsageRecord], profile: str | None = None) -> Decide:
    async def decide(group: str, a: str, b: str) -> tuple[bool, str]:
        key = f"{group}|{min(norm(a), norm(b))}|{max(norm(a), norm(b))}"
        cached = await repo.resolution(key)
        if cached is not None:
            return cached[0], cached[1] or a
        with pii_scope():
            res = await get_structured("entity_resolution", ResolutionDecision, profile=profile).ainvoke(
                lambda provider: [
                    SystemMessage(content=load_prompt("entity_resolution", provider)),
                    HumanMessage(content=f"Entity kind: {group}\nName A: {a}\nName B: {b}"),
                ]
            )
        usage.extend(res.usage)
        await repo.save_resolution(key, res.value.same, res.value.canonical_name)
        return res.value.same, res.value.canonical_name or a

    return decide


def llm_summarizer(usage: list[UsageRecord], profile: str | None = None) -> comm.Summarizer:
    async def summarize(members: list[Entity], rels: list[Relation]) -> tuple[str, str]:
        names = {e.id: e.name for e in members}
        lines = [
            f"- {e.type}: {e.name}" + (f" — {e.description[:200]}" if e.description else "") for e in members
        ]
        edges = [
            f"- {names[r.src]} {r.type} {names[r.dst]}" for r in rels if r.src in names and r.dst in names
        ]
        with pii_scope():
            res = await get_text("community_summary", profile=profile).ainvoke(
                lambda provider: [
                    SystemMessage(content=load_prompt("community_summary", provider)),
                    HumanMessage(
                        content="Entities:\n"
                        + "\n".join(lines[:60])
                        + "\n\nRelations:\n"
                        + "\n".join(edges[:80])
                    ),
                ]
            )
        usage.extend(res.usage)
        title, summary = "", res.value.strip()
        for line in res.value.splitlines():
            if line.lower().startswith("title:"):
                title = line.split(":", 1)[1].strip()
            elif line.lower().startswith("summary:"):
                summary = line.split(":", 1)[1].strip()
        return title or members[0].name, summary

    return summarize


async def build_graph(
    pool: AsyncConnectionPool[Any],
    embedder: Embedder,
    taxonomy_path: Path,
    *,
    extractor: ExtractorKind = "auto",
    force: bool = False,
    concurrency: int = 4,
    profile: str | None = None,
) -> BuildReport:
    report = BuildReport()
    usage: list[UsageRecord] = []
    profile_repo, kg_repo = ProfileRepository(pool), KGRepository(pool)

    # 1. taxonomy: seed file + aliases learned earlier (source='llm')
    seed = load_taxonomy(taxonomy_path)
    await kg_repo.seed_taxonomy(seed.rows())
    taxonomy = Taxonomy.from_rows(await kg_repo.taxonomy_rows())
    # keep exact-case information from the seed file for mention detection
    taxonomy = Taxonomy.from_entries(
        [*seed.entries.values(), *(e for k, e in taxonomy.entries.items() if k not in seed.entries)]
    )

    # 2. per-chunk extraction (cached)
    chunks = await profile_repo.all_chunks()
    report.chunks = len(chunks)
    cache = await kg_repo.extractions()
    rules = RuleExtractor(taxonomy)
    chosen: Extractor = rules if extractor == "rules" else LLMExtractor(taxonomy, profile)
    report.extractor = chosen.name

    def stale(c: dict[str, Any]) -> bool:
        hit = cache.get(c["chunk_id"])
        return (
            force
            or hit is None
            or hit["content_hash"] != c["content_hash"]
            or hit["extractor"] != chosen.name
        )

    todo = [c for c in chunks if stale(c)]
    report.cached = len(chunks) - len(todo)
    sem = asyncio.Semaphore(concurrency)

    async def run_one(c: dict[str, Any], ex: Extractor) -> None:
        inp = ChunkInput(c["chunk_id"], c["heading"], c["text"], c["doc_type"], c["doc_title"])
        async with sem:
            out = await ex.extract(inp)
        usage.extend(out.usage)
        await kg_repo.save_extraction(c["chunk_id"], c["content_hash"], ex.name, out.result.model_dump())
        report.extracted += 1

    if todo and extractor == "auto" and chosen.name == "llm":
        try:  # probe with one chunk: no key / no credit -> deterministic extractor for this build
            await run_one(todo[0], chosen)
            todo = todo[1:]
        except Exception as exc:
            note = f"LLM extractor unavailable ({type(exc).__name__}: {str(exc)[:160]}); used rules extractor"
            log.warning(note)
            report.notes.append(note)
            chosen, report.extractor = rules, rules.name
            todo = [c for c in chunks if stale(c)]
            report.cached = len(chunks) - len(todo)
    await asyncio.gather(*(run_one(c, chosen) for c in todo))

    # 3. resolve + relate
    extractions = [
        (cid, ExtractionResult.model_validate(row["result"]))
        for cid, row in (await kg_repo.extractions()).items()
    ]
    decide = llm_decider(kg_repo, usage, profile) if chosen.name == "llm" else None
    entities, relations, rr = await resolve(extractions, taxonomy, embedder, decide=decide)
    for k in (
        "llm_decisions",
        "merged_by_taxonomy",
        "merged_by_similarity",
        "dropped_relations",
        "derived_relations",
    ):
        setattr(report, k, getattr(rr, k))

    # 4. communities (+ summaries, reused when membership is unchanged)
    found = comm.detect(entities, relations)
    previous = await kg_repo.community_summaries()
    summarize = llm_summarizer(usage, profile) if chosen.name == "llm" else comm.rule_summary
    for c in found:
        if c.members_hash in previous and previous[c.members_hash][1]:
            c.title, c.summary = previous[c.members_hash]
            continue
        members = [entities[i] for i in comm.degree_rank(c, relations)]
        c.title, c.summary = await summarize(members, comm.internal_relations(c, relations))
    member_of = {eid: c.id for c in found for eid in c.entity_ids}

    # 5. embeddings + atomic materialisation
    ent_list = list(entities.values())
    ent_vecs = await embedder.embed_documents(
        [f"{e.name}: {e.description}" if e.description else e.name for e in ent_list]
    )
    com_vecs = await embedder.embed_documents([f"{c.title}. {c.summary}" for c in found]) if found else []
    await kg_repo.replace_graph(
        [
            {
                "id": e.id,
                "type": e.type,
                "name": e.name,
                "canonical_name": e.canonical_name,
                "aliases": sorted(e.aliases - {e.name}),
                "description": e.description,
                "evidence_chunk_ids": sorted(e.evidence),
                "embedding": v,
                "embedding_model": embedder.model_id,
                "community_id": member_of.get(e.id),
            }
            for e, v in zip(ent_list, ent_vecs, strict=True)
        ],
        [
            {
                "id": uuid.uuid5(r.src, f"{r.type}:{r.dst}"),
                "src": r.src,
                "dst": r.dst,
                "type": r.type,
                "weight": r.weight,
                "origin": r.origin,
                "evidence_chunk_ids": sorted(r.evidence),
            }
            for r in relations
        ],
        [
            {
                "id": c.id,
                "level": c.level,
                "title": c.title,
                "summary": c.summary,
                "entity_ids": c.entity_ids,
                "members_hash": c.members_hash,
                "embedding": v,
                "embedding_model": embedder.model_id,
            }
            for c, v in zip(found, com_vecs, strict=True)
        ],
    )
    report.entities, report.relations, report.communities = len(entities), len(relations), len(found)
    report.cost_usd = round(_usage_cost(usage), 6)
    log.info("knowledge graph built", extra=safe_extra(report.as_dict()))
    return report
