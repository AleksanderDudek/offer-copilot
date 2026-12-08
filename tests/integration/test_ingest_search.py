from typing import Any

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from app.config import ROOT
from mcp_servers.profile_kb.service import ProfileKB
from retrieval.ingest import ingest_profile

EXAMPLE = ROOT / "data" / "profile.example"


async def test_ingest_is_incremental(clean_db: AsyncConnectionPool[Any], tmp_path: Any) -> None:
    emb = HashEmbedder(256)
    first = await ingest_profile(clean_db, EXAMPLE, emb)
    assert first.added == 4 and first.chunks_embedded == first.chunks_inserted > 10
    second = await ingest_profile(clean_db, EXAMPLE, emb)
    assert second.unchanged == 4 and second.chunks_embedded == 0
    # A different embedding model re-embeds everything (the old vectors are never mixed in)
    third = await ingest_profile(clean_db, EXAMPLE, HashEmbedder(128))
    assert third.chunks_embedded == first.chunks_inserted


async def test_edit_touches_only_changed_chunks(clean_db: AsyncConnectionPool[Any], tmp_path: Any) -> None:
    for name in ("cv.md", "projects.md"):
        (tmp_path / name).write_text((EXAMPLE / name).read_text())
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, tmp_path, emb)
    p = tmp_path / "projects.md"
    p.write_text(p.read_text().replace("300 GitHub stars", "450 GitHub stars"))
    (tmp_path / "cv.md").unlink()
    rep = await ingest_profile(clean_db, tmp_path, emb)
    assert (rep.updated, rep.removed, rep.chunks_inserted, rep.chunks_deleted, rep.chunks_embedded) == (
        1,
        1,
        1,
        1,
        1,
    )


async def test_search_mcp_server_finds_the_mcp_project(clean_db: AsyncConnectionPool[Any]) -> None:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, EXAMPLE, emb)
    kb = ProfileKB(clean_db, emb)
    res = await kb.search("MCP server", k=3)
    assert res.hits[0].heading.endswith("Project: MCP Tooling Platform")
    assert set(res.hits[0].ranks) == {"vector", "text"}
    assert res.chunk_ids == [h.chunk_id for h in res.hits]


async def test_documents_api(clean_db: AsyncConnectionPool[Any]) -> None:
    await ingest_profile(clean_db, EXAMPLE, HashEmbedder(64))
    kb = ProfileKB(clean_db, HashEmbedder(64))
    docs = {d.path: d for d in await kb.list_documents()}
    assert docs["cv.md"].doc_type == "cv" and docs["cv.md"].chunks > 3
    doc = await kb.get_document("cv.md")
    assert doc is not None and doc.content.startswith("---") and len(doc.chunk_ids) == docs["cv.md"].chunks
    assert await kb.get_document("nope.md") is None
