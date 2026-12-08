from agentkit.llm.config import ModelsConfig
from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT
from kg.extract import ChunkInput, LLMExtractor, RuleExtractor
from kg.resolve import resolve
from kg.schema import ExtractedEntity, ExtractedRelation, ExtractionResult, relation_allowed
from kg.taxonomy import load_taxonomy

TAX = load_taxonomy(ROOT / "data" / "taxonomy" / "skills.yaml")

PROJECT_CHUNK = ChunkInput(
    chunk_id="c1",
    heading="Projects > Project: MCP Tooling Platform",
    doc_type="projects",
    text="""- **Company:** Fintera
- **Role:** Lead AI Engineer
- **Stack:** Python, Model Context Protocol, k8s, pytest
- **Domain:** Customer support

Three MCP servers exposing tools to Claude-based agents, built with LangChain agents.

**Achievements**
- 60% of tier-1 tickets triaged automatically by a multi-agent workflow.
""",
)


def rels(result: ExtractionResult) -> set[tuple[str, str, str]]:
    return {(r.source, r.type, r.target) for r in result.relations}


def test_rule_extractor_reads_project_conventions() -> None:
    res = RuleExtractor(TAX).extract_sync(PROJECT_CHUNK)
    names = {(e.type, e.name) for e in res.entities}
    assert {
        ("Project", "MCP Tooling Platform"),
        ("Company", "Fintera"),
        ("Role", "Lead AI Engineer"),
        ("Domain", "Customer support"),
        ("Technology", "Kubernetes"),
        ("Technology", "pytest"),
    } <= names
    r = rels(res)
    assert ("Kubernetes", "USED_IN", "MCP Tooling Platform") in r  # k8s canonicalised
    assert ("LangChain", "USED_IN", "MCP Tooling Platform") in r  # mentioned in the description
    assert ("MCP Tooling Platform", "PART_OF", "Fintera") in r
    assert ("Lead AI Engineer", "WORKED_AT", "Fintera") in r
    ach = next(e.name for e in res.entities if e.type == "Achievement")
    assert (ach, "PART_OF", "MCP Tooling Platform") in r
    assert (ach, "DEMONSTRATES", "Multi-agent systems") in r
    assert all(relation_allowed(t, *_types(res, s, d)) for s, t, d in r)


def _types(res: ExtractionResult, s: str, d: str) -> tuple[str, str]:
    by = {e.name: e.type for e in res.entities}
    return by[s], by[d]


def test_rule_extractor_cv_experience_heading() -> None:
    chunk = ChunkInput(
        "c2",
        "Alex > Experience > InsurePoint — Senior Python Engineer (2019-06 – 2023-02)",
        "- Migrated the platform to Kubernetes with Terraform.",
        doc_type="cv",
    )
    r = rels(RuleExtractor(TAX).extract_sync(chunk))
    assert ("Senior Python Engineer", "WORKED_AT", "InsurePoint") in r
    assert ("Terraform", "USED_IN", "Senior Python Engineer") in r


async def test_llm_extractor_is_augmented_with_taxonomy_mentions(fakes: dict[str, FakeChatModel]) -> None:
    fakes["primary"].responder = [
        ExtractionResult(
            entities=[ExtractedEntity(name="MCP Tooling Platform", type="Project")], relations=[]
        )
    ]
    out = await LLMExtractor(TAX).extract(PROJECT_CHUNK)
    names = {e.name for e in out.result.entities}
    assert {"MCP Tooling Platform", "Kubernetes", "LangChain", "Python"} <= names
    assert out.usage and out.usage[0].task == "kg_extraction"
    prompt = fakes["primary"].calls[0]["messages"][1].content
    assert "<profile_fragment" in prompt and "Fintera" in prompt


def ex(
    chunk: str, entities: list[tuple[str, str]], relations: list[tuple[str, str, str]]
) -> tuple[str, ExtractionResult]:
    return chunk, ExtractionResult(
        entities=[ExtractedEntity(name=n, type=t) for n, t in entities],  # type: ignore[arg-type]
        relations=[ExtractedRelation(source=s, type=t, target=d) for s, t, d in relations],  # type: ignore[arg-type]
    )


async def test_resolution_merges_by_taxonomy_and_punctuation_keeps_distinct_skills(
    fake_config: ModelsConfig,
) -> None:
    extractions = [
        ex(
            "a",
            [("k8s", "Technology"), ("Support Copilot", "Project"), ("LangChain", "Technology")],
            [("k8s", "USED_IN", "Support Copilot"), ("LangChain", "USED_IN", "Support Copilot")],
        ),
        ex(
            "b",
            [("Kubernetes", "Skill"), ("Support-Copilot", "Project"), ("LangGraph", "Technology")],
            [("Kubernetes", "USED_IN", "Support-Copilot"), ("Support-Copilot", "USED_IN", "LangGraph")],
        ),
    ]
    ents, relations, report = await resolve(extractions, TAX, HashEmbedder(256))
    by_name = {e.name: e for e in ents.values()}
    k8s = by_name["Kubernetes"]
    assert "k8s" in k8s.aliases and k8s.evidence == {"a", "b"} and k8s.type == "Technology"
    assert len([e for e in ents.values() if e.type == "Project"]) == 1
    assert {"LangChain", "LangGraph"} <= set(by_name)  # never merged
    used = [r for r in relations if r.type == "USED_IN" and r.src == k8s.id]
    assert len(used) == 1 and used[0].evidence == {"a", "b"} and used[0].weight == 2.0
    assert report.dropped_relations == 1  # Project USED_IN Technology breaks the schema
    sub = [r for r in relations if r.type == "SUBSKILL_OF"]
    assert [(ents[r.src].name, ents[r.dst].name, r.origin) for r in sub] == [
        ("LangGraph", "LangChain", "taxonomy")
    ]
    assert all(r.evidence for r in relations)


async def test_resolution_asks_llm_for_ambiguous_pairs(fake_config: ModelsConfig) -> None:
    asked: list[tuple[str, str]] = []

    async def decide(group: str, a: str, b: str) -> tuple[bool, str]:
        asked.append((a, b))
        return True, "Claims Pipeline"

    extractions = [
        ex("a", [("Claims Pipeline", "Project")], []),
        ex("b", [("Claims Pipelines", "Project")], []),
    ]
    ents, _, report = await resolve(extractions, TAX, HashEmbedder(256), decide=decide, name_threshold=0.6)
    assert asked and report.llm_decisions == 1
    [only] = ents.values()
    assert only.name == "Claims Pipeline" and only.evidence == {"a", "b"}
