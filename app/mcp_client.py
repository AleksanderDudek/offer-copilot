"""Tool gateway: the only way graph nodes reach data or the network (MCP servers).

``MCPToolGateway`` keeps one long-lived MCP session per server (stdio subprocesses locally, streamable
HTTP in compose) opened through ``langchain-mcp-adapters``. Nodes call tools deterministically with
``call(server, tool, args)`` or hand LangChain tools to a model for bounded agent loops. Each call emits
a ``tool_called`` event and a JSON log line.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack
from typing import Any, Protocol

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp import ClientSession

from app.config import Settings
from app.observability import emit

log = logging.getLogger(__name__)

SERVERS = {
    "offers": "mcp_servers.offers.server",
    "profile_kb": "mcp_servers.profile_kb.server",
    "tracker": "mcp_servers.tracker.server",
}


class ToolCallError(RuntimeError):
    def __init__(self, server: str, tool: str, message: str) -> None:
        super().__init__(f"{server}.{tool}: {message}")
        self.server, self.tool, self.message = server, tool, message


class ToolGateway(Protocol):
    async def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> Any: ...

    async def langchain_tools(self, server: str, names: Sequence[str]) -> list[BaseTool]: ...


def connections_from_settings(settings: Settings, env: dict[str, str] | None = None) -> dict[str, Any]:
    if settings.mcp_transport == "streamable_http":
        urls = {
            "offers": settings.mcp_offers_url,
            "profile_kb": settings.mcp_profile_kb_url,
            "tracker": settings.mcp_tracker_url,
        }
        return {name: {"transport": "streamable_http", "url": url} for name, url in urls.items()}
    child_env = {**os.environ, **(env or {})}
    return {
        name: {"transport": "stdio", "command": sys.executable, "args": ["-m", module], "env": child_env}
        for name, module in SERVERS.items()
    }


def _summarise(args: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in args.items():
        s = v if isinstance(v, (int, float, bool)) or v is None else str(v)
        out[k] = s[:120] + "…" if isinstance(s, str) and len(s) > 120 else s
    return out


class MCPToolGateway:
    def __init__(self, connections: dict[str, Any]) -> None:
        self.connections = connections
        self.client = MultiServerMCPClient(connections)
        self._stack: AsyncExitStack | None = None
        self._sessions: dict[str, ClientSession] = {}
        self._tools: dict[str, list[BaseTool]] = {}
        self._locks = {name: asyncio.Lock() for name in connections}

    async def start(self) -> None:
        self._stack = AsyncExitStack()
        for name in self.connections:
            await self._open(name)

    async def _open(self, name: str) -> ClientSession:
        assert self._stack is not None, "call start() first"
        session = await self._stack.enter_async_context(self.client.session(name))
        self._sessions[name] = session
        self._tools[name] = await load_mcp_tools(session, server_name=name)
        return session

    async def close(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
        self._stack = None
        self._sessions.clear()
        self._tools.clear()

    async def __aenter__(self) -> MCPToolGateway:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> Any:
        args = args or {}
        started = time.monotonic()
        try:
            result = await self._call_once(server, tool, args)
        except ToolCallError as exc:
            self._report(server, tool, args, started, str(exc.message))
            raise
        except Exception as exc:  # transport failure: reopen the session once and retry
            log.warning("mcp session failed, reconnecting", extra={"server": server, "error": repr(exc)})
            try:
                async with self._locks[server]:
                    await self._open(server)
                result = await self._call_once(server, tool, args)
            except ToolCallError as exc2:
                self._report(server, tool, args, started, exc2.message)
                raise
            except Exception as exc2:
                self._report(server, tool, args, started, repr(exc2))
                raise ToolCallError(server, tool, f"transport error: {exc2!r}") from exc2
        self._report(server, tool, args, started, None)
        return result

    async def _call_once(self, server: str, tool: str, args: dict[str, Any]) -> Any:
        session = self._sessions.get(server)
        if session is None:
            raise ToolCallError(server, tool, "server not connected")
        result = await session.call_tool(tool, args)
        text = "\n".join(getattr(c, "text", "") for c in result.content if getattr(c, "type", "") == "text")
        if result.isError:
            raise ToolCallError(server, tool, text or "tool error")
        data = result.structuredContent
        if data is None:
            try:
                return json.loads(text) if text else None
            except ValueError:
                return text
        if isinstance(data, dict) and set(data) == {"result"}:
            return data["result"]
        return data

    def _report(
        self, server: str, tool: str, args: dict[str, Any], started: float, error: str | None
    ) -> None:
        ms = int((time.monotonic() - started) * 1000)
        payload = {"server": server, "tool": tool, "args": _summarise(args), "ms": ms, "ok": error is None}
        if error:
            payload["error"] = error[:300]
        emit("tool_called", payload)
        log.info("tool call", extra=payload)

    async def langchain_tools(self, server: str, names: Sequence[str]) -> list[BaseTool]:
        tools = self._tools.get(server, [])
        return [t for t in tools if t.name in names]

    async def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, session in self._sessions.items():
            try:
                async with asyncio.timeout(5):
                    await session.send_ping()
                out[name] = {"ok": True, "tools": [t.name for t in self._tools.get(name, [])]}
            except Exception as exc:
                out[name] = {"ok": False, "error": repr(exc)[:200]}
        for name in self.connections:
            out.setdefault(name, {"ok": False, "error": "not connected"})
        return out
