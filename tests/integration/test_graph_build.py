from typing import Any

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.config import ModelsConfig
from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT
from kg.build import build_graph
from kg.repository import KGRepository
from retrieval.ingest import ingest_profile

EXAMPLE = ROOT / "data" / "profile.example"
TAX = ROOT / "data" / "taxonomy" / "skills.yaml"


async def q(pool: AsyncConnectionPool[Any], sql: str, *args: Any) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, args)
        return list(await cur.fetchall())


async def test_rules_graph_on_example_profile(clean_db: AsyncConnectionPool[Any]) -> None:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, EXAMPLE, emb)
    report = await build_graph(clean_db, emb, TAX, extractor="rules")
    assert report.extractor == "rules" and report.entities > 40 and report.relations > 80
    stats = await KGRepository(clean_db).stats()
    assert stats["unsourced"] == 0
    # provenance points at real chunks
    orphans = await q(
        clean_db,
        """SELECT count(*) AS n FROM kg_relations r, unnest(r.evidence_chunk_ids) e
                                   WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.id = e)""",
    )
    assert orphans[0]["n"] == 0
    # taxonomy merge: one Kubernetes node, no "k8s" node
    names = [
        r["name"]
        for r in await q(
            clean_db, "SELECT name FROM kg_entities WHERE name ILIKE ANY(%s)", ["k8s", "kubernetes"]
        )
    ]
    assert names == ["Kubernetes"]
    assert report.communities >= 3


async def test_build_is_incremental(clean_db: AsyncConnectionPool[Any], tmp_path: Any) -> None:
    emb = HashEmbedder(256)
    (tmp_path / "projects.md").write_text((EXAMPLE / "projects.md").read_text())
    await ingest_profile(clean_db, tmp_path, emb)
    first = await build_graph(clean_db, emb, TAX, extractor="rules")
    again = await build_graph(clean_db, emb, TAX, extractor="rules")
    assert again.extracted == 0 and again.cached == first.chunks
    assert (again.entities, again.relations) == (first.entities, first.relations)
    p = tmp_path / "projects.md"
    p.write_text(p.read_text().replace("pytest", "pytest, Neo4j"))
    await ingest_profile(clean_db, tmp_path, emb)
    third = await build_graph(clean_db, emb, TAX, extractor="rules")
    assert third.extracted == 1
    assert await q(clean_db, "SELECT 1 FROM kg_entities WHERE name = 'Neo4j'")


async def test_auto_falls_back_to_rules_when_llm_is_unavailable(
    clean_db: AsyncConnectionPool[Any], fakes: dict[str, FakeChatModel]
) -> None:
    class CreditError(Exception):
        status_code = 400

    fakes["primary"].fail_with = [CreditError("credit balance is too low")]
    emb = HashEmbedder(64)
    await ingest_profile(clean_db, EXAMPLE, emb)
    report = await build_graph(clean_db, emb, TAX, extractor="auto")
    assert report.extractor == "rules" and "CreditError" in report.notes[0]
    assert report.entities > 0


async def test_llm_graph_uses_cached_extractions(
    clean_db: AsyncConnectionPool[Any], fake_config: ModelsConfig, fakes: dict[str, FakeChatModel]
) -> None:
    from kg.schema import ExtractedEntity, ExtractionResult

    fakes["primary"].responder = lambda msgs, schema, tools: (
        ExtractionResult(entities=[ExtractedEntity(name="k8s", type="Technology")])
        if schema is ExtractionResult
        else "Title: Theme\nSummary: Something."
    )
    emb = HashEmbedder(64)
    await ingest_profile(clean_db, EXAMPLE, emb)
    first = await build_graph(clean_db, emb, TAX, extractor="llm")
    assert first.extractor == "llm" and first.extracted == first.chunks and first.cost_usd > 0
    second = await build_graph(clean_db, emb, TAX, extractor="llm")
    assert second.extracted == 0
    rows = await q(clean_db, "SELECT aliases FROM kg_entities WHERE name = 'Kubernetes'")
    assert rows and "k8s" in rows[0]["aliases"]
