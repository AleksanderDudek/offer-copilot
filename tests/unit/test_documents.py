"""Document parsers, chunking strategies, blob store — specs/003-documents-and-chunking."""

from __future__ import annotations

import io
import itertools
import uuid
import zipfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from agentkit.llm.embeddings import HashEmbedder, Vector
from app.api.routes import knowledge_base_health
from retrieval import parsers
from retrieval.blobs import BlobNotFoundError, LocalBlobStore, blob_key
from retrieval.chunking import Doc, chunk_document, chunk_fixed, chunk_semantic, scan_profile
from retrieval.config import ChunkingConfig, load_retrieval_config
from retrieval.parsers import ParseError, parse_document, sniff
from tests.doc_fixtures import make_docx, make_pdf


def doc_of(body: str, title: str = "Doc") -> Doc:
    return Doc(uuid.uuid4(), "d.md", title, "note", {}, body, body, "h")


def test_sniff_trusts_bytes_not_extensions() -> None:
    assert sniff(make_pdf([["x"]]), "cv.txt") == "pdf"
    assert sniff(make_docx(), "cv.bin") == "docx"
    assert sniff(b"# Hi", "a.md") == "markdown" and sniff(b"hi", "a.txt") == "text"
    zipped = io.BytesIO()
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.writestr("evil.sh", "rm -rf /")
    with pytest.raises(ParseError, match="not a Word document"):
        sniff(zipped.getvalue(), "cv.docx")
    with pytest.raises(ParseError, match="binary"):
        sniff(b"\x7fELF\x00\x00\x00", "cv.md")
    with pytest.raises(ParseError, match="not a valid PDF"):
        sniff(b"just text", "cv.pdf")


def test_pdf_text_layer() -> None:
    data = make_pdf([["Senior AI Engineer", "Python and LangGraph"], ["Second page: Kubernetes"]])
    parsed = parse_document(data, "cv.pdf")
    assert parsed.parser == "pypdf" and parsed.pages == 2 and parsed.metadata["format"] == "pdf"
    assert "Python and LangGraph" in parsed.text and "Kubernetes" in parsed.text
    with pytest.raises(ParseError, match="no text layer"):
        parse_document(make_pdf([[]]), "scan.pdf")
    with pytest.raises(ParseError, match="pages"):
        parsers.PdfParser(max_pages=1).parse(data, "cv.pdf")
    with pytest.raises(ParseError, match="cannot read the PDF"):
        parse_document(b"%PDF-1.4\ngarbage that is not a pdf at all" * 3, "bad.pdf")


def test_docx_becomes_markdown() -> None:
    parsed = parse_document(make_docx(), "cv.docx")
    lines = parsed.text.splitlines()
    assert lines[0] == "# Jan Kowalski" and parsed.title == "Jan Kowalski"
    assert "## Experience" in lines and "## Skills" in lines
    assert "- Shipped an MCP platform with 14 tools" in lines
    assert "| Skill | Years |" in lines and "| Python \\| FastAPI | 8 |" in lines


def test_docx_bomb_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parsers, "MAX_DOCX_UNCOMPRESSED", 100)
    with pytest.raises(ParseError, match="expands"):
        parse_document(make_docx(), "cv.docx")
    with pytest.raises(ParseError, match="limit"):
        parse_document(b"x" * 50, "a.txt", max_bytes=10)
    with pytest.raises(ParseError, match="empty"):
        parse_document(b"  \n", "a.txt")
    assert parse_document("Zażółć gęślą jaźń".encode("cp1250"), "pl.txt").text == "Zażółć gęślą jaźń"


def test_fixed_windows_overlap_and_cover() -> None:
    words = [f"word{i}" for i in range(400)]
    chunks = chunk_fixed(doc_of(" ".join(words), "Notes"), max_chars=300, overlap=60)
    assert all(len(c.text) <= 300 and c.heading == "Notes" and c.strategy == "fixed" for c in chunks)
    for a, b in itertools.pairwise(chunks):
        assert a.text.split()[-1] in b.text.split()[:15]  # consecutive windows share text
    covered = {w for c in chunks for w in c.text.split()}
    assert covered == set(words)
    assert [c.ord for c in chunks] == list(range(len(chunks)))


class TopicEmbedder:
    """Two orthogonal topics: sentences about Python vs sentences about cooking."""

    model_id = "topic:2"

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return [
            np.array([1.0, 0.05], dtype=np.float32)
            if "python" in t.lower()
            else np.array([0.05, 1.0], np.float32)
            for t in texts
        ]

    async def embed_query(self, text: str) -> Vector:
        return (await self.embed_documents([text]))[0]


async def test_semantic_splits_at_topic_change() -> None:
    py = [f"Python fact number {i} is about typing and asyncio in services." for i in range(5)]
    food = [f"Cooking tip number {i} is about roasting vegetables slowly." for i in range(5)]
    body = "## Notes\n" + " ".join(py + food)
    chunks = await chunk_semantic(doc_of(body), TopicEmbedder(), max_chars=1500, percentile=80, min_chars=50)
    assert len(chunks) == 2
    assert all("Python" in s for s in chunks[0].text.splitlines())
    assert all("Cooking" in s for s in chunks[1].text.splitlines())
    assert {c.heading for c in chunks} == {"Notes"} and {c.strategy for c in chunks} == {"semantic"}
    small = await chunk_semantic(doc_of(body), TopicEmbedder(), max_chars=200, percentile=80, min_chars=50)
    assert all(len(c.text) <= 200 for c in small) and len(small) > 2


async def test_chunk_document_dispatch() -> None:
    d = doc_of("# A\n\ntext one\n\n# B\n\ntext two")
    assert {c.strategy for c in await chunk_document(d, ChunkingConfig())} == {"markdown_headers"}
    assert {c.strategy for c in await chunk_document(d, ChunkingConfig(strategy="fixed"))} == {"fixed"}
    with pytest.raises(ValueError, match="embedder"):
        await chunk_document(d, ChunkingConfig(strategy="semantic"))
    sem = await chunk_document(d, ChunkingConfig(strategy="semantic"), HashEmbedder(64))
    assert [c.heading for c in sem] == ["A", "B"]


def test_retrieval_config(tmp_path: Path) -> None:
    assert load_retrieval_config(tmp_path / "missing.yaml").chunking.strategy == "markdown_headers"
    (tmp_path / "r.yaml").write_text(
        "chunking:\n  strategy: fixed\n  max_chars: 800\nrerank:\n  enabled: true\n"
    )
    cfg = load_retrieval_config(tmp_path / "r.yaml")
    assert (cfg.chunking.strategy, cfg.chunking.max_chars, cfg.rerank.enabled) == ("fixed", 800, True)
    with pytest.raises(ValidationError):
        ChunkingConfig(max_chars=400, overlap_chars=300)
    with pytest.raises(ValidationError):
        ChunkingConfig(strategy="sentences")  # type: ignore[arg-type]


def test_parser_preferences(monkeypatch: pytest.MonkeyPatch) -> None:
    builtin = parsers.build_parsers(("builtin",))
    assert [p.name for p in builtin] == ["markdown", "text", "pypdf", "python-docx"]

    def no_docling(self: parsers.DoclingParser) -> None:
        raise RuntimeError("docling is not installed")

    monkeypatch.setattr(parsers.DoclingParser, "__init__", no_docling)
    parsers.build_parsers.cache_clear()
    assert parsers.build_parsers(("docling", "builtin")) == builtin  # missing extra: built-ins remain
    assert parsers.parser_for("pdf", parsers.build_parsers(("docling",))).name == "pypdf"
    with pytest.raises(ValueError, match="unknown parser"):
        parsers.build_parsers(("tika",))
    parsers.build_parsers.cache_clear()
    cfg = load_retrieval_config(Path("config/retrieval.yaml"))
    assert cfg.parsers.prefer == ["builtin"]
    assert cfg.chunking.max_chars == 800  # chosen by evals/chunking_experiment.py (docs/reports/chunking.md)


async def test_retriever_passes_search_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from retrieval import retriever as retriever_mod
    from retrieval.config import RetrievalConfig, SearchConfig

    seen: dict[str, object] = {}

    async def fake_search(pool: object, embedder: object, query: str, **kw: object) -> list[object]:
        seen.update(kw)
        return []

    monkeypatch.setattr(retriever_mod, "hybrid_search", fake_search)
    cfg = RetrievalConfig(search=SearchConfig(k=3, candidates=7, rrf_k=10))
    r = retriever_mod.PgHybridRetriever(None, HashEmbedder(8), cfg)  # type: ignore[arg-type]
    assert await r.search("python") == []
    assert seen == {"k": 3, "candidates": 7, "rrf_k": 10}


def test_scan_profile_mixed_formats(tmp_path: Path) -> None:
    (tmp_path / "skills.md").write_text("---\ntitle: Skills\n---\n# Skills\n\nPython, Rust")
    (tmp_path / "cv.pdf").write_bytes(make_pdf([["Jan Kowalski", "Senior AI Engineer at Fintera"]]))
    (tmp_path / "projects.docx").write_bytes(make_docx())
    (tmp_path / "scan.pdf").write_bytes(make_pdf([[]]))
    (tmp_path / "photo.png").write_bytes(b"\x89PNG")
    (tmp_path / ".hidden.md").write_text("# secret")
    scan = scan_profile(tmp_path)
    docs = {d.path: d for d in scan.docs}
    assert set(docs) == {"skills.md", "cv.pdf", "projects.docx"}
    assert docs["cv.pdf"].doc_type == "cv" and docs["cv.pdf"].metadata["parser"] == "pypdf"
    assert "Senior AI Engineer" in docs["cv.pdf"].body and docs["projects.docx"].title == "Jan Kowalski"
    assert set(scan.errors) == {"scan.pdf"} and "no text layer" in scan.errors["scan.pdf"]


async def test_local_blob_store(tmp_path: Path) -> None:
    store = LocalBlobStore(tmp_path)
    uri = await store.put(b"%PDF-1.4 hello", "../../etc/My CV (final).pdf")
    assert uri.startswith("local://") and ".." not in uri and uri.endswith("/My_CV_final_.pdf")
    assert await store.get(uri) == b"%PDF-1.4 hello"
    assert await store.put(b"%PDF-1.4 hello", "other.pdf") != uri  # same bytes, other name
    assert blob_key(b"a", "x.md").split("/")[0] == blob_key(b"a", "y.md").split("/")[0]
    for bad in ("local://../../etc/passwd", "s3://bucket/x", "local:///etc/passwd"):
        with pytest.raises(BlobNotFoundError):
            await store.get(bad)
    assert await store.delete(uri) is True and await store.delete(uri) is False
    with pytest.raises(BlobNotFoundError):
        await store.get(uri)


def test_health_reports_stale_index() -> None:
    fresh = knowledge_base_health(
        {"embeddings": {"hash:256": 10}, "chunk_strategies": {"markdown_headers": 10}, "entities": 5},
        "hash:256",
    )
    assert fresh["reindex_needed"] is False and "warning" not in fresh
    stale = knowledge_base_health(
        {
            "embeddings": {"hash:256": 10},
            "chunk_strategies": {"fixed": 4, "markdown_headers": 6},
            "entities": 5,
        },
        "fastembed:x",
    )
    assert stale["reindex_needed"] is True
    assert (
        "another model" in stale["warning"]
        and "4 chunks were cut with another chunking strategy" in stale["warning"]
    )
    empty = knowledge_base_health({"embeddings": {}, "chunk_strategies": {}}, "hash:256")
    assert "profile is empty" in empty["warning"]


def test_search_backend_config_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """specs/015 AC14: ``retrieval.backend`` and ``azure_ai_search.index``, overridable from the environment; the
    profile KB's cache key changes with them (another backend may rank differently)."""
    from typing import cast

    from mcp_servers.profile_kb.service import ProfileKB
    from retrieval.azure.settings import AzureSettings
    from retrieval.backends import BackendConfigError, validate_backends
    from retrieval.config import RetrievalEnv, get_retrieval_config

    shipped = load_retrieval_config(Path("config/retrieval.yaml"), env=RetrievalEnv(_env_file=None))  # type: ignore[call-arg]
    assert (shipped.backend, shipped.azure_ai_search.index) == ("pg", "offer-copilot-chunks")
    env = RetrievalEnv(
        _env_file=None, retrieval_backend="azure_ai_search", azure_search_index="offer-copilot-staging"
    )  # type: ignore[call-arg]
    cfg = load_retrieval_config(Path("config/retrieval.yaml"), env=env)
    assert (cfg.backend, cfg.azure_ai_search.index) == ("azure_ai_search", "offer-copilot-staging")
    for bad in ("Offer_Copilot", "-chunks", "a--b", "x" * 129):
        with pytest.raises(ValidationError):
            load_retrieval_config(env=RetrievalEnv(_env_file=None, azure_search_index=bad))  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        load_retrieval_config(env=RetrievalEnv(_env_file=None, retrieval_backend="elastic"))  # type: ignore[call-arg]

    class Stub:
        async def search(self, query: str, k: int | None = None) -> list[Any]:
            return []

        async def aclose(self) -> None:
            return None

    def fingerprint() -> str:
        get_retrieval_config.cache_clear()
        return ProfileKB(cast(Any, None), HashEmbedder(8), retriever=Stub())._fingerprint

    try:
        assert validate_backends(("search",)) == {"search": "pg"}
        pg = fingerprint()
        monkeypatch.setenv("RETRIEVAL_BACKEND", "azure_ai_search")
        on_azure = fingerprint()
        monkeypatch.setenv("AZURE_SEARCH_INDEX", "offer-copilot-staging")
        assert len({pg, on_azure, fingerprint()}) == 3
        with pytest.raises(BackendConfigError, match="AZURE_SEARCH_ENDPOINT"):
            validate_backends(("search",), azure=AzureSettings(_env_file=None))  # type: ignore[call-arg]
        s = AzureSettings(_env_file=None, azure_search_endpoint="https://copilot.search.windows.net")  # type: ignore[call-arg]
        assert validate_backends(("search",), azure=s) == {
            "search": "azure_ai_search, index offer-copilot-staging (entra)"
        }
    finally:
        get_retrieval_config.cache_clear()
