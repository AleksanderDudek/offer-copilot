"""Tool gateway: the only way graph nodes reach data or the network (MCP servers).

``MCPToolGateway`` keeps one long-lived MCP session per server (stdio subprocesses locally, streamable
HTTP in compose), opened through ``langchain-mcp-adapters``. Each session is owned by its own task:
anyio requires a session to be entered and exited in the same task, so callers never touch the context
managers - they use the live session, and a reconnect is a signal to the owner task.

Nodes call tools deterministically with ``call(server, tool, args)`` or hand LangChain tools to a model
for bounded agent loops. Each call emits a ``tool_called`` event and a JSON log line.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp import ClientSession
from mcp.shared.exceptions import McpError

from agentkit.mcp.validation import cache_output_validators
from agentkit.tracing import emit, inject_context, safe_extra, span

log = logging.getLogger(__name__)


class ToolCallError(RuntimeError):
    def __init__(self, server: str, tool: str, message: str) -> None:
        super().__init__(f"{server}.{tool}: {message}")
        self.server, self.tool, self.message = server, tool, message


class ToolGateway(Protocol):
    async def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> Any: ...

    async def langchain_tools(self, server: str, names: Sequence[str]) -> list[BaseTool]: ...


def _summarise(args: dict[str, Any]) -> dict[str, Any]:
    """Arguments for the run's event log (``tool_called``), each text cut to 120 characters."""
    out: dict[str, Any] = {}
    for k, v in args.items():
        s = v if isinstance(v, (int, float, bool)) or v is None else str(v)
        out[k] = s[:120] + "…" if isinstance(s, str) and len(s) > 120 else s
    return out


def _shape(args: dict[str, Any]) -> dict[str, Any]:
    """Arguments for the process log: numbers and flags as they are, any other value only by its length. A query, a
    requirement name or an offer's title is the candidate's or the offer's text, and logs are kept outside the
    system (docs/governance/data-retention.md)."""
    return {
        k: v if isinstance(v, (int, float, bool)) or v is None else f"<{len(str(v))} chars>"
        for k, v in args.items()
    }


@dataclass
class _Slot:
    """One MCP server connection, owned by a single task."""

    ready: asyncio.Event = field(default_factory=asyncio.Event)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    stopping: bool = False
    session: ClientSession | None = None
    tools: list[BaseTool] = field(default_factory=list)
    error: BaseException | None = None
    task: asyncio.Task[None] | None = None
    generation: int = 0  # bumped on every successful (re)connect
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class _TransportError(Exception):
    """The session broke (not a tool or protocol error); carries the session generation that failed."""

    def __init__(self, generation: int) -> None:
        super().__init__(generation)
        self.generation = generation


class MCPToolGateway:
    def __init__(self, connections: dict[str, Any], connect_timeout: float = 60.0) -> None:
        self.connections = connections
        self.client = MultiServerMCPClient(connections)
        self.connect_timeout = connect_timeout
        self._slots: dict[str, _Slot] = {}

    # ---- connection lifecycle --------------------------------------------------------------------

    async def _own(self, name: str, slot: _Slot) -> None:
        while True:
            slot.wake.clear()
            try:
                async with self.client.session(name) as session:
                    cache_output_validators(session)  # before any call, the LangChain tools' included
                    slot.tools = await load_mcp_tools(session, server_name=name)
                    slot.session, slot.error = session, None
                    slot.generation += 1
                    slot.ready.set()
                    await slot.wake.wait()
            except Exception as exc:
                slot.error = exc
                slot.ready.set()
                log.warning("mcp server unavailable", extra={"server": name, "error": repr(exc)[:300]})
                if not slot.stopping:
                    await slot.wake.wait()  # reconnect only when a caller asks for it
            finally:
                slot.session = None
            if slot.stopping:
                return

    async def start(self) -> None:
        for name in self.connections:
            slot = self._slots[name] = _Slot()
            slot.task = asyncio.create_task(self._own(name, slot), name=f"mcp-{name}")
        async with asyncio.timeout(self.connect_timeout):
            await asyncio.gather(*(s.ready.wait() for s in self._slots.values()))
        failed = {n: repr(s.error) for n, s in self._slots.items() if s.session is None}
        if failed:
            await self.close()
            raise RuntimeError(f"MCP servers failed to start: {failed}")

    async def _reconnect(self, name: str, seen_generation: int) -> ClientSession:
        """One reconnect for everyone: callers that saw the same broken session share it."""
        slot = self._slots[name]
        async with slot.lock:
            if slot.session is not None and slot.generation != seen_generation:
                return slot.session  # another caller already reconnected
            slot.ready.clear()
            slot.wake.set()
            async with asyncio.timeout(self.connect_timeout):
                await slot.ready.wait()
            if slot.session is None:
                raise ToolCallError(name, "-", f"reconnect failed: {slot.error!r}")
            return slot.session

    async def close(self) -> None:
        for slot in self._slots.values():
            slot.stopping = True
            slot.wake.set()
        await asyncio.gather(*(s.task for s in self._slots.values() if s.task), return_exceptions=True)
        self._slots.clear()

    async def __aenter__(self) -> MCPToolGateway:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ---- calls -----------------------------------------------------------------------------------

    async def call(self, server: str, tool: str, args: dict[str, Any] | None = None) -> Any:
        args = args or {}
        with span(f"tool:{server}.{tool}", kind="tool", attributes={"mcp.server": server, "mcp.tool": tool}):
            return await self._call_traced(server, tool, args)

    async def _call_traced(self, server: str, tool: str, args: dict[str, Any]) -> Any:
        started = time.monotonic()
        try:
            result = await self._call_once(server, tool, args)
        except ToolCallError as exc:
            self._report(server, tool, args, started, exc.message)
            raise
        except _TransportError as exc:  # broken session: reconnect once (shared), then retry once
            log.warning(
                "mcp session failed, reconnecting", extra={"server": server, "error": repr(exc.__cause__)}
            )
            try:
                await self._reconnect(server, exc.generation)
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
        slot = self._slots.get(server)
        if slot is None:
            raise ToolCallError(server, tool, "unknown MCP server")
        session = slot.session or await self._reconnect(server, slot.generation)
        generation = slot.generation
        try:
            # W3C trace context travels in the request's _meta: the server continues the same trace.
            result = await session.call_tool(tool, args, meta=inject_context() or None)
        except McpError as exc:  # the server answered with a protocol error: the connection is fine
            raise ToolCallError(server, tool, str(exc)) from exc
        except Exception as exc:
            raise _TransportError(generation) from exc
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
        payload: dict[str, Any] = {
            "server": server,
            "tool": tool,
            "args": _summarise(args),
            "ms": ms,
            "ok": error is None,
        }
        if error:
            payload["error"] = error[:300]
        emit("tool_called", payload)
        log.info("tool call", extra=safe_extra({**payload, "args": _shape(args)}))

    async def langchain_tools(self, server: str, names: Sequence[str]) -> list[BaseTool]:
        slot = self._slots.get(server)
        return [t for t in (slot.tools if slot else []) if t.name in names]

    async def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, slot in self._slots.items():
            if slot.session is None:
                continue
            try:
                async with asyncio.timeout(5):
                    await slot.session.send_ping()
                out[name] = {"ok": True, "tools": [t.name for t in slot.tools]}
            except Exception as exc:
                out[name] = {"ok": False, "error": repr(exc)[:200]}
        for name in self.connections:
            out.setdefault(name, {"ok": False, "error": "not connected"})
        return out
