from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from app.config import ROOT
from kg.build import build_graph
from mcp_servers.profile_kb.service import ProfileKB
from retrieval.ingest import ingest_profile

EXAMPLE = ROOT / "data" / "profile.example"
TAX = ROOT / "data" / "taxonomy" / "skills.yaml"
EMB = HashEmbedder(256)


@pytest.fixture
async def kb(clean_db: AsyncConnectionPool[Any]) -> ProfileKB:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    await build_graph(clean_db, EMB, TAX, extractor="rules")
    return ProfileKB(clean_db, EMB)


async def test_langgraph_is_transferable_through_langchain(kb: ProfileKB) -> None:
    res = await kb.graph_search("LangGraph")
    assert res.match_type == "transferable"
    assert [e.name for e in res.related] == ["LangChain"] and res.related[0].via == "SUBSKILL_OF"
    path = res.paths[0]
    assert path.nodes[:2] == ["LangGraph", "LangChain"] and path.relations[0] == "SUBSKILL_OF"
    assert path.nodes[2] in {"Support Copilot", "MCP Tooling Platform"}
    assert path.rendered.startswith("LangGraph —SUBSKILL_OF→ LangChain —USED_IN→ ")
    assert path.evidence_chunk_ids and res.chunk_ids
    assert any("LangChain" in h.text for h in res.hits)


async def test_alias_is_direct_with_paths_to_projects(kb: ProfileKB) -> None:
    res = await kb.graph_search("k8s")
    assert res.canonical == "Kubernetes" and res.match_type == "direct"
    ends = {p.nodes[-1] for p in res.paths}
    assert "Claims Document Pipeline" in ends
    assert all(p.evidence_chunk_ids for p in res.paths)


async def test_parent_requirement_is_met_by_a_child_skill(kb: ProfileKB) -> None:
    res = await kb.graph_search("Cloud")
    assert res.match_type == "direct" and "AWS" in {e.name for e in res.matched}


async def test_sibling_is_transferable(kb: ProfileKB) -> None:
    res = await kb.graph_search("Qdrant")
    assert res.match_type == "transferable"
    assert {e.name for e in res.related} >= {"pgvector"}


async def test_unknown_skill_is_none(kb: ProfileKB) -> None:
    res = await kb.graph_search("Rust")
    assert res.match_type == "none" and res.paths == []


async def test_explain_path(kb: ProfileKB) -> None:
    path = await kb.explain_path("LangChain", "Fintera")
    assert path is not None
    assert path.nodes[0] == "LangChain" and path.nodes[-1] == "Fintera" and len(path.nodes) == 3
    assert path.evidence_chunk_ids
    virtual = await kb.explain_path("LangGraph", "Support Copilot")
    assert virtual is not None and virtual.nodes[:2] == ["LangGraph", "LangChain"]
    assert await kb.explain_path("Rust", "Fintera") is None


async def test_global_search_and_canonicalize(kb: ProfileKB) -> None:
    res = await kb.global_search("MCP Tooling Platform Model Context Protocol", k=2)
    assert res.communities and res.chunk_ids
    assert any("MCP Tooling Platform" in c.top_entities for c in res.communities)
    names = {c.name: c for c in await kb.canonicalize(["k8s", "LangGraph", "Cobol"])}
    assert names["k8s"].canonical == "Kubernetes" and names["k8s"].in_profile
    assert names["LangGraph"].parent == "LangChain" and not names["LangGraph"].in_profile
    assert names["Cobol"].canonical is None
    stats = await kb.stats()
    assert stats["entities"] > 0 and stats["unsourced"] == 0


async def test_literal_mention_counts_for_skills_outside_the_taxonomy(kb: ProfileKB) -> None:
    ocr = await kb.graph_search("OCR")  # "runs OCR and a document classifier" in projects.md
    assert ocr.match_type == "direct" and "profile text" in ocr.explanation
    assert any("OCR" in h.text for h in ocr.hits)
    git = await kb.graph_search("Git")  # only "GitHub" appears: no whole-word mention
    assert git.match_type == "none"
