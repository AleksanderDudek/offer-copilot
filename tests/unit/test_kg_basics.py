from pathlib import Path

import numpy as np
import pytest

from agentkit.llm.embeddings import HashEmbedder, cosine
from app.config import ROOT
from kg.taxonomy import Taxonomy, TaxonomyEntry, load_taxonomy
from retrieval.chunking import chunk_doc, load_doc, load_profile
from retrieval.hybrid import rrf, tsquery_for

EXAMPLE = ROOT / "data" / "profile.example"
TAXONOMY = ROOT / "data" / "taxonomy" / "skills.yaml"


def test_rrf_rewards_agreement() -> None:
    scores = rrf({"vector": ["a", "b", "c"], "text": ["b", "d"]})
    assert max(scores, key=scores.__getitem__) == "b"
    assert scores["b"] == pytest.approx(1 / 62 + 1 / 61)


def test_tsquery_is_sanitised() -> None:
    assert tsquery_for("MCP server; DROP TABLE x--") == "mcp:* | server:* | drop:* | table:*"
    assert tsquery_for("!!") is None


def test_hash_embedder_is_deterministic_and_lexically_sensitive() -> None:
    import asyncio

    e = HashEmbedder(128)
    a, b, c = asyncio.run(e.embed_documents(["MCP server in Python", "Python MCP servers", "cooking pasta"]))
    assert np.allclose(a, asyncio.run(e.embed_query("MCP server in Python")))
    assert cosine(a, b) > cosine(a, c)


def test_chunking_example_profile() -> None:
    docs = {d.path: d for d in load_profile(EXAMPLE)}
    assert set(docs) == {"cv.md", "projects.md", "skills.md", "o-mnie.md"}
    assert docs["projects.md"].doc_type == "projects"
    chunks = chunk_doc(docs["projects.md"])
    headings = [c.heading for c in chunks]
    assert "Projects > Project: MCP Tooling Platform" in headings
    mcp = next(c for c in chunks if c.heading.endswith("MCP Tooling Platform"))
    assert "**Stack:**" in mcp.text and "Achievements" in mcp.text
    cv_headings = [c.heading for c in chunk_doc(docs["cv.md"])]
    assert any(h.endswith("Fintera — Lead AI Engineer (2023-03 – present)") for h in cv_headings)


def test_chunk_ids_are_stable_across_unrelated_edits(tmp_path: Path) -> None:
    p = tmp_path / "a.md"
    p.write_text("# A\n\n## One\nfirst\n\n## Two\nsecond\n")
    before = {c.heading: c.id for c in chunk_doc(load_doc(p, tmp_path))}
    p.write_text("# A\n\n## One\nfirst\n\n## Two\nsecond, edited\n")
    after = {c.heading: c.id for c in chunk_doc(load_doc(p, tmp_path))}
    assert before["A > One"] == after["A > One"]
    assert before["A > Two"] != after["A > Two"]


def test_long_sections_are_split(tmp_path: Path) -> None:
    p = tmp_path / "long.md"
    p.write_text("## Big\n" + "\n\n".join(f"para {i} " + "x" * 300 for i in range(10)))
    chunks = chunk_doc(load_doc(p, tmp_path), max_chars=700)
    assert len(chunks) > 3 and all(len(c.text) <= 700 for c in chunks)
    assert {c.heading for c in chunks} == {"Big"}


def test_taxonomy_canonical_and_relations() -> None:
    tax = load_taxonomy(TAXONOMY)
    assert tax.canonical("k8s") == "Kubernetes"
    assert tax.canonical("  Lang   Graph ") == "LangGraph"
    assert tax.parent("LangGraph") == "LangChain"
    assert "LangGraph" in tax.children("LangChain")
    related = {name: rel for name, rel, _ in tax.related("Qdrant")}
    assert related["Vector databases"] == "SUBSKILL_OF" and related["pgvector"] == "RELATED_TO"
    assert tax.ancestors("LangGraph") == ["LangChain", "LLM frameworks"]


def test_taxonomy_mentions_respect_word_boundaries_and_case() -> None:
    tax = load_taxonomy(TAXONOMY)
    text = "Built MCP servers on k8s with Claude-based agents; LLM-as-judge evals. Let's go! Go and golang."
    found = tax.find_mentions(text)
    assert found[:4] == ["Model Context Protocol", "Kubernetes", "Claude API", "LLM evaluation"]
    assert found.count("Go") == 1  # "go" (lower case English) is ignored, "Go"/"golang" counted once
    assert "Python" not in tax.find_mentions("pythonic monty")


def test_taxonomy_rows_and_from_rows_roundtrip() -> None:
    tax = Taxonomy.from_entries(
        [TaxonomyEntry("LangGraph", ("lang graph",), "LangChain"), TaxonomyEntry("LangChain")]
    )
    rebuilt = Taxonomy.from_rows(tax.rows())
    assert rebuilt.canonical("lang graph") == "LangGraph"
    assert rebuilt.parent("langgraph") == "LangChain"


def test_taxonomy_resolve_name_is_lenient() -> None:
    tax = load_taxonomy(TAXONOMY)
    assert tax.resolve_name("Model Context Protocol (MCP)") == "Model Context Protocol"
    assert tax.resolve_name("LLM evaluation practices") == "LLM evaluation"
    assert tax.resolve_name("Multi-agent systems design") == "Multi-agent systems"
    assert tax.resolve_name("Neo4j (Knowledge graphs)") == "Neo4j"
    assert tax.resolve_name("Vector search") == "Vector databases"
    assert tax.resolve_name("Basket weaving") is None
