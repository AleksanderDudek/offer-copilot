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


async def test_strategy_change_rechunks_and_mixed_formats(
    clean_db: AsyncConnectionPool[Any], tmp_path: Any
) -> None:
    from retrieval.config import ChunkingConfig
    from tests.doc_fixtures import make_docx, make_pdf

    (tmp_path / "projects.md").write_text((EXAMPLE / "projects.md").read_text())
    (tmp_path / "cv.pdf").write_bytes(make_pdf([["Jan Kowalski", "Rust and WebAssembly side projects"]]))
    (tmp_path / "extra.docx").write_bytes(make_docx())
    (tmp_path / "scan.pdf").write_bytes(make_pdf([[]]))
    emb = HashEmbedder(256)
    first = await ingest_profile(clean_db, tmp_path, emb)
    assert first.added == 3 and first.chunk_strategy == "markdown_headers" and not first.rechunked
    assert set(first.errors) == {"scan.pdf"}
    kb = ProfileKB(clean_db, emb)
    assert (await kb.stats())["chunk_strategies"] == {"markdown_headers": first.chunks_inserted}
    hit = (await kb.search("WebAssembly", k=1)).hits[0]
    assert "WebAssembly" in hit.text

    again = await ingest_profile(
        clean_db, tmp_path, emb, chunking=ChunkingConfig(strategy="fixed", max_chars=600)
    )
    assert again.rechunked and again.unchanged == 3 and again.chunks_inserted > 0
    assert set((await kb.stats())["chunk_strategies"]) == {"fixed"}
    stable = await ingest_profile(
        clean_db, tmp_path, emb, chunking=ChunkingConfig(strategy="fixed", max_chars=600)
    )
    assert not stable.rechunked and stable.chunks_inserted == 0
    # a file that stops parsing keeps its previous version instead of disappearing
    (tmp_path / "cv.pdf").write_bytes(make_pdf([[]]))
    broken = await ingest_profile(
        clean_db, tmp_path, emb, chunking=ChunkingConfig(strategy="fixed", max_chars=600)
    )
    assert broken.removed == 0 and "cv.pdf" in broken.errors


class ReverseReranker:
    name = "reverse"

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def scores(self, query: str, texts: Any) -> list[float]:
        self.seen = list(texts)
        return [float(i) for i in range(len(texts))]  # last candidate first


class BrokenReranker:
    name = "broken"

    async def scores(self, query: str, texts: Any) -> list[float]:
        raise RuntimeError("model download failed")


async def test_rerank_reorders_and_degrades(clean_db: AsyncConnectionPool[Any]) -> None:
    from retrieval.retriever import PgHybridRetriever

    emb = HashEmbedder(256)
    await ingest_profile(clean_db, EXAMPLE, emb)
    # Compare with what the reranker itself received, not with a second search: SQL leaves the order of equal
    # ranks undefined, so two searches need not agree (this flaked once in a full run).
    reverse = ReverseReranker()
    reranked = await PgHybridRetriever(clean_db, emb, reranker=reverse).search("MCP server", k=3)
    assert len(reverse.seen) > 3
    assert [f"{h.heading}\n{h.text}" for h in reranked] == list(reversed(reverse.seen))[:3]
    assert [h.ranks["rerank"] for h in reranked] == [1, 2, 3]
    fallback = await PgHybridRetriever(clean_db, emb, reranker=BrokenReranker()).search("MCP server", k=3)
    assert len(fallback) == 3 and all("rerank" not in h.ranks for h in fallback)
    assert [h.score for h in fallback] == sorted((h.score for h in fallback), reverse=True)  # fused order
