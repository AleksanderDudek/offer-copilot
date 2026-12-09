"""MCP server ``profile-kb``: hybrid RAG + GraphRAG over the candidate profile (read-only, no LLM).

Run: ``python -m mcp_servers.profile_kb.server`` (stdio) or ``... --transport http --port 8102``.
"""

from __future__ import annotations

import asyncio

from mcp.server.fastmcp.exceptions import ToolError

from agentkit.cache import make_cache
from agentkit.llm.embeddings import CachedQueryEmbedder, get_embedder
from app.config import get_settings
from app.db import apply_migrations, create_pool
from kg.graph_retrieval import CanonicalName, GlobalSearchResult, GraphSearchResult, PathOut
from mcp_servers.common import logged, make_server, run
from mcp_servers.profile_kb.service import DocumentInfo, DocumentOut, ProfileKB, SearchResult

mcp = make_server(
    "profile-kb",
    "Read-only knowledge base about the job candidate: hybrid search over profile documents and a "
    "knowledge graph of skills, projects, achievements and companies. Every result carries chunk ids.",
)

_kb: ProfileKB | None = None
_lock = asyncio.Lock()


async def kb() -> ProfileKB:
    global _kb
    async with _lock:
        if _kb is None:
            s = get_settings()
            if s.apply_migrations:
                await apply_migrations(s.database_url)
            _kb = ProfileKB(
                await create_pool(s.database_url, max_size=4),
                CachedQueryEmbedder(get_embedder()),
                cache=make_cache(s.cache_backend, s.redis_url),
                ttl_s=s.profile_cache_ttl_s,
            )
            _kb.start_watcher()
    return _kb


@mcp.tool()
@logged("profile-kb")
async def search(query: str, k: int = 6) -> SearchResult:
    """Hybrid search (vector + full text, fused with RRF) over profile chunks."""
    return await (await kb()).search(query, k)


@mcp.tool()
@logged("profile-kb")
async def list_documents() -> list[DocumentInfo]:
    """All profile documents with their type (cv, projects, skills, preferences ...)."""
    return await (await kb()).list_documents()


@mcp.tool()
@logged("profile-kb")
async def get_document(doc_id: str) -> DocumentOut:
    """Full text of one profile document, by id or path (e.g. 'cv.md')."""
    doc = await (await kb()).get_document(doc_id)
    if doc is None:
        raise ToolError(f"no document {doc_id!r}")
    return doc


@mcp.tool()
@logged("profile-kb")
async def graph_search(skill: str, hops: int = 2, k: int = 8) -> GraphSearchResult:
    """Knowledge-graph search for one required skill. Returns match_type direct / transferable / none,
    the entities, the graph paths to projects and achievements (with evidence) and the fused chunks."""
    return await (await kb()).graph_search(skill, hops, k)


@mcp.tool()
@logged("profile-kb")
async def explain_path(from_entity: str, to_entity: str) -> PathOut:
    """Shortest path between two entities (e.g. 'LangGraph' -> 'Fintera') with its evidence chunk ids."""
    path = await (await kb()).explain_path(from_entity, to_entity)
    if path is None:
        raise ToolError(f"no path between {from_entity!r} and {to_entity!r}")
    return path


@mcp.tool()
@logged("profile-kb")
async def global_search(question: str, k: int = 3) -> GlobalSearchResult:
    """Questions about the profile as a whole, answered from community summaries of the graph."""
    return await (await kb()).global_search(question, k)


@mcp.tool()
@logged("profile-kb")
async def canonicalize(names: list[str]) -> list[CanonicalName]:
    """Map skill names (from an offer) to canonical taxonomy names; says whether each is in the profile."""
    return await (await kb()).canonicalize(names)


@mcp.tool()
@logged("profile-kb")
async def kb_stats() -> dict[str, object]:
    """Counts of documents, chunks per embedding model, entities, relations and communities."""
    return await (await kb()).stats()


if __name__ == "__main__":
    run(mcp, default_port=8102, backends=("search",))
