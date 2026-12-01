"""Community detection (Louvain) over the knowledge graph and per-community summaries."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import networkx as nx

from kg.resolve import Entity, Relation

Summarizer = Callable[[list[Entity], list[Relation]], Awaitable[tuple[str, str]]]
"""(members, internal relations) -> (title, summary)"""


@dataclass
class Community:
    id: int
    entity_ids: list[uuid.UUID]
    members_hash: str
    title: str = ""
    summary: str = ""
    level: int = 0
    extra: dict[str, object] = field(default_factory=dict)


def detect(entities: dict[uuid.UUID, Entity], relations: list[Relation], seed: int = 42) -> list[Community]:
    # Insertion order influences Louvain even with a fixed seed: sort for reproducible communities.
    g = nx.Graph()
    g.add_nodes_from(sorted(entities, key=str))
    for r in sorted(relations, key=lambda r: (str(r.src), str(r.dst), r.type)):
        if g.has_edge(r.src, r.dst):
            g[r.src][r.dst]["weight"] += r.weight
        else:
            g.add_edge(r.src, r.dst, weight=r.weight)
    groups = nx.community.louvain_communities(g, weight="weight", seed=seed) if g.number_of_edges() else []
    # Singletons without edges are not interesting communities.
    groups = [grp for grp in groups if len(grp) > 1]
    groups.sort(key=lambda grp: (-len(grp), sorted(str(x) for x in grp)))
    out: list[Community] = []
    for i, grp in enumerate(groups):
        ids = sorted(grp, key=str)
        digest = hashlib.sha256("|".join(str(x) for x in ids).encode()).hexdigest()[:16]
        out.append(Community(id=i, entity_ids=ids, members_hash=digest))
    return out


def internal_relations(c: Community, relations: list[Relation]) -> list[Relation]:
    members = set(c.entity_ids)
    return [r for r in relations if r.src in members and r.dst in members]


def degree_rank(c: Community, relations: list[Relation]) -> list[uuid.UUID]:
    deg: dict[uuid.UUID, float] = dict.fromkeys(c.entity_ids, 0.0)
    for r in internal_relations(c, relations):
        deg[r.src] += r.weight
        deg[r.dst] += r.weight
    return sorted(deg, key=lambda k: (-deg[k], str(k)))


async def rule_summary(members: list[Entity], rels: list[Relation]) -> tuple[str, str]:
    """Deterministic summary used without an LLM: the most connected projects and skills."""
    projects = [e.name for e in members if e.type == "Project"]
    skills = [e.name for e in members if e.type in ("Technology", "Skill")]
    achievements = [e.description or e.name for e in members if e.type == "Achievement"]
    head = (projects or skills or [members[0].name])[:2]
    title = " / ".join(head)
    parts = []
    if projects:
        parts.append("Projects: " + ", ".join(projects[:5]) + ".")
    if skills:
        parts.append("Skills: " + ", ".join(skills[:10]) + ".")
    if achievements:
        parts.append("Results: " + "; ".join(achievements[:3]) + ".")
    return title, " ".join(parts)
