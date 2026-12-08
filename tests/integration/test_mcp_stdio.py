"""Real MCP round trip: the servers run as stdio subprocesses, reached through langchain-mcp-adapters."""

from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from agentkit.tracing import bind_emitter
from app.config import ROOT, Settings
from app.mcp_client import MCPToolGateway, ToolCallError, connections_from_settings
from kg.build import build_graph
from retrieval.ingest import ingest_profile

EXAMPLE = ROOT / "data" / "profile.example"


async def test_stdio_round_trip(clean_db: AsyncConnectionPool[Any], migrated_url: str) -> None:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, EXAMPLE, emb)
    await build_graph(clean_db, emb, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")

    env = {
        "DATABASE_URL": migrated_url,
        "EMBEDDINGS_MODEL": "hash:256",
        "APPLY_MIGRATIONS": "false",
        "LOG_LEVEL": "WARNING",
    }
    conns = connections_from_settings(Settings(_env_file=None), env)
    conns = {k: v for k, v in conns.items() if k in ("offers", "profile_kb")}
    events: list[tuple[str, dict[str, Any]]] = []
    async with MCPToolGateway(conns) as gw:
        with bind_emitter(lambda t, d: events.append((t, d))):
            res = await gw.call("profile_kb", "graph_search", {"skill": "LangGraph"})
            assert res["match_type"] == "transferable"
            assert res["paths"][0]["nodes"][:2] == ["LangGraph", "LangChain"]

            docs = await gw.call("profile_kb", "list_documents")
            assert {d["path"] for d in docs} == {"cv.md", "projects.md", "skills.md", "o-mnie.md"}

            parsed = await gw.call(
                "offers", "parse_offer", {"html": "<main><h1>Dev</h1><p>Python</p></main>"}
            )
            assert parsed["title"] == "Dev"

            with pytest.raises(ToolCallError, match="allowlist"):
                await gw.call("offers", "fetch_offer", {"url": "https://evil.example.org/job"})

        # a reconnect replaces the session (new subprocess) and calls keep working
        await gw._reconnect("offers", gw._slots["offers"].generation)
        again = await gw.call("offers", "parse_offer", {"html": "<main><h1>Again</h1></main>"})
        assert again["title"] == "Again"

        tools = await gw.langchain_tools("profile_kb", ["search", "explain_path"])
        assert sorted(t.name for t in tools) == ["explain_path", "search"]
        health = await gw.health()
        assert health["offers"]["ok"] and "graph_search" in health["profile_kb"]["tools"]

    kinds = [(t, d["tool"], d["ok"]) for t, d in events]
    assert kinds == [
        ("tool_called", "graph_search", True),
        ("tool_called", "list_documents", True),
        ("tool_called", "parse_offer", True),
        ("tool_called", "fetch_offer", False),
    ]  # (the post-reconnect call ran outside the emitter scope)


async def test_concurrent_reconnects_are_coalesced(migrated_url: str) -> None:
    import asyncio

    env = {
        "DATABASE_URL": migrated_url,
        "EMBEDDINGS_MODEL": "hash:256",
        "APPLY_MIGRATIONS": "false",
        "LOG_LEVEL": "WARNING",
    }
    conns = {
        k: v for k, v in connections_from_settings(Settings(_env_file=None), env).items() if k == "offers"
    }
    async with MCPToolGateway(conns) as gw:
        slot = gw._slots["offers"]
        seen = slot.generation
        await asyncio.gather(*(gw._reconnect("offers", seen) for _ in range(5)))
        assert slot.generation == seen + 1  # five callers, one reconnect
        res = await gw.call("offers", "parse_offer", {"html": "<main><h1>Ok</h1></main>"})
        assert res["title"] == "Ok"
