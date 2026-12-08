"""Entity resolution and relation materialisation.

1. Canonicalise names through the taxonomy (k8s -> Kubernetes); Skill and Technology are one group.
2. Merge identical canonical names; union aliases and evidence chunk ids.
3. Find near-duplicates by name-embedding similarity (>= threshold). With a ``decide`` callback (LLM task
   ``entity_resolution``) ambiguous pairs are adjudicated; without one, only names that are equal after
   removing punctuation/spaces are merged (conservative, deterministic).
4. Map extracted relations onto resolved entities, drop the ones that break the schema rules, merge
   duplicates (weight = number of supporting chunks).
5. Derive SUBSKILL_OF / RELATED_TO between skills from the taxonomy, and RELATED_TO from description
   similarity; derived edges carry the evidence of the two entities they connect.
"""

from __future__ import annotations

import itertools
import logging
import re
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

from agentkit.llm.embeddings import Embedder, cosine
from kg.schema import SKILL_TYPES, ExtractionResult, relation_allowed
from kg.taxonomy import Taxonomy, norm
from retrieval.chunking import NAMESPACE

log = logging.getLogger(__name__)

Decide = Callable[[str, str, str], Awaitable[tuple[bool, str]]]
"""(type, name_a, name_b) -> (same, canonical)"""


@dataclass
class Entity:
    id: uuid.UUID
    type: str
    name: str
    canonical_name: str
    aliases: set[str] = field(default_factory=set)
    description: str = ""
    evidence: set[str] = field(default_factory=set)
    type_votes: Counter[str] = field(default_factory=Counter)


@dataclass
class Relation:
    src: uuid.UUID
    dst: uuid.UUID
    type: str
    origin: Literal["extracted", "taxonomy", "similarity"] = "extracted"
    weight: float = 1.0
    evidence: set[str] = field(default_factory=set)


@dataclass
class ResolveReport:
    entities: int = 0
    relations: int = 0
    merged_by_taxonomy: int = 0
    merged_by_similarity: int = 0
    llm_decisions: int = 0
    dropped_relations: int = 0
    derived_relations: int = 0


def group_of(type_: str) -> str:
    return "skill" if type_ in SKILL_TYPES else type_


def entity_id(group: str, canonical: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"entity:{group}:{norm(canonical)}")


_ALNUM = re.compile(r"[\W_]+", re.UNICODE)


def squash(name: str) -> str:
    return _ALNUM.sub("", name.casefold())


async def resolve(
    extractions: list[tuple[str, ExtractionResult]],
    taxonomy: Taxonomy,
    embedder: Embedder,
    *,
    decide: Decide | None = None,
    name_threshold: float = 0.9,
    related_threshold: float = 0.85,
) -> tuple[dict[uuid.UUID, Entity], list[Relation], ResolveReport]:
    report = ResolveReport()
    entities: dict[tuple[str, str], Entity] = {}
    # (chunk_id, raw name casefold) -> group key, to resolve relation endpoints per chunk
    local: dict[tuple[str, str], tuple[str, str]] = {}

    for chunk_id, result in extractions:
        for e in result.entities:
            raw = e.name.strip()
            if not raw:
                continue
            group = group_of(e.type)
            canonical = (taxonomy.canonical(raw) if group == "skill" else None) or raw
            if canonical != raw:
                report.merged_by_taxonomy += 1
            key = (group, norm(canonical))
            ent = entities.get(key)
            if ent is None:
                ent = entities[key] = Entity(
                    id=entity_id(group, canonical), type=e.type, name=canonical, canonical_name=canonical
                )
            ent.aliases.add(raw)
            ent.evidence.add(chunk_id)
            ent.type_votes[e.type] += 1
            if e.description and len(e.description) > len(ent.description):
                ent.description = e.description
            local[(chunk_id, raw.casefold())] = key

    # ---- near-duplicate merge -------------------------------------------------------------------
    redirect: dict[tuple[str, str], tuple[str, str]] = {}
    by_group: dict[str, list[tuple[str, str]]] = {}
    for key in entities:
        by_group.setdefault(key[0], []).append(key)
    for group, keys in by_group.items():
        if len(keys) < 2:
            continue
        names = [entities[k].name for k in keys]
        vecs = await embedder.embed_documents(names)
        for (i, a), (j, b) in itertools.combinations(enumerate(keys), 2):
            if a in redirect or b in redirect:
                continue
            ea, eb = entities[a], entities[b]
            same_squash = squash(ea.name) == squash(eb.name)
            sim = cosine(vecs[i], vecs[j])
            if not same_squash and sim < name_threshold:
                continue
            if group == "skill" and taxonomy.canonical(ea.name) and taxonomy.canonical(eb.name):
                continue  # two distinct taxonomy skills are never merged (LangChain vs LangGraph)
            same, preferred = same_squash, ea.name
            if not same_squash and decide is not None:
                same, preferred = await decide(group, ea.name, eb.name)
                report.llm_decisions += 1
            if same:
                keep, drop = (a, b) if norm(preferred) != norm(eb.name) else (b, a)
                _absorb(entities[keep], entities[drop])
                redirect[drop] = keep
                report.merged_by_similarity += 1
    for drop in redirect:
        entities.pop(drop, None)

    def final(key: tuple[str, str]) -> tuple[str, str]:
        while key in redirect:
            key = redirect[key]
        return key

    for ent in entities.values():
        if group_of(ent.type) == "skill":
            ent.type = "Technology" if ent.type_votes["Technology"] >= ent.type_votes["Skill"] else "Skill"

    # ---- relations ----------------------------------------------------------------------------
    rels: dict[tuple[uuid.UUID, uuid.UUID, str], Relation] = {}
    for chunk_id, result in extractions:
        for r in result.relations:
            ks = local.get((chunk_id, r.source.strip().casefold()))
            kd = local.get((chunk_id, r.target.strip().casefold()))
            if ks is None or kd is None:
                report.dropped_relations += 1
                continue
            src, dst = entities[final(ks)], entities[final(kd)]
            if src.id == dst.id or not relation_allowed(r.type, src.type, dst.type):
                report.dropped_relations += 1
                continue
            rel = rels.setdefault((src.id, dst.id, r.type), Relation(src.id, dst.id, r.type))
            rel.evidence.add(chunk_id)
    for rel in rels.values():
        rel.weight = float(len(rel.evidence))

    # ---- derived relations: taxonomy hierarchy + description similarity ------------------------
    skills: list[Entity] = [x for x in entities.values() if group_of(x.type) == "skill"]
    by_name = {norm(x.canonical_name): x for x in skills}
    for child in skills:
        parent = taxonomy.parent(child.canonical_name)
        if parent and (parent_ent := by_name.get(norm(parent))):
            _derive(rels, child, parent_ent, "SUBSKILL_OF", "taxonomy", 0.8, report)
    for s1, s2 in itertools.combinations(skills, 2):
        p1, p2 = taxonomy.parent(s1.canonical_name), taxonomy.parent(s2.canonical_name)
        if p1 and p2 and norm(p1) == norm(p2):
            _derive(rels, s1, s2, "RELATED_TO", "taxonomy", 0.5, report)
    described = [x for x in skills if x.description]
    if len(described) > 1:
        dvecs = await embedder.embed_documents([f"{x.name}: {x.description}" for x in described])
        linked = {(k[0], k[1]) for k in rels} | {(k[1], k[0]) for k in rels}
        for (i1, d1), (i2, d2) in itertools.combinations(enumerate(described), 2):
            sim = cosine(dvecs[i1], dvecs[i2])
            if sim >= related_threshold and (d1.id, d2.id) not in linked:
                _derive(rels, d1, d2, "RELATED_TO", "similarity", round(float(sim), 3), report)

    by_id = {e.id: e for e in entities.values()}
    report.entities = len(by_id)
    report.relations = len(rels)
    return by_id, list(rels.values()), report


def _absorb(keep: Entity, drop: Entity) -> None:
    keep.aliases |= drop.aliases | {drop.name}
    keep.evidence |= drop.evidence
    keep.type_votes.update(drop.type_votes)
    if len(drop.description) > len(keep.description):
        keep.description = drop.description


def _derive(
    rels: dict[tuple[uuid.UUID, uuid.UUID, str], Relation],
    a: Entity,
    b: Entity,
    type_: str,
    origin: Literal["taxonomy", "similarity"],
    weight: float,
    report: ResolveReport,
) -> None:
    if (a.id, b.id, type_) in rels or (b.id, a.id, type_) in rels:
        return
    evidence = {sorted(a.evidence)[0], sorted(b.evidence)[0]}
    rels[(a.id, b.id, type_)] = Relation(a.id, b.id, type_, origin=origin, weight=weight, evidence=evidence)
    report.derived_relations += 1
