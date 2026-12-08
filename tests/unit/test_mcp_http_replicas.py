"""specs/014 AC4: behind a Kubernetes Service the API's long-lived MCP session reaches whichever replica the Service
picks, so the HTTP transport keeps no session on the server, and the API's client opens a connection per request,
so the Service (which balances connections) spreads the calls."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP

from app.mcp_client import per_request_http_client
from mcp_servers.common import http_app

TOKEN = "t0ken-for-replica-tests"


def probe(json_response: bool = False) -> FastMCP[Any]:
    server = FastMCP("probe")
    server.settings.json_response = json_response

    @server.tool()
    def ping() -> str:
        return "pong"

    return server


@asynccontextmanager
async def replica(app: Any) -> AsyncIterator[int]:
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    task = asyncio.create_task(uv.serve())
    for _ in range(500):
        if uv.started or task.done():
            break
        await asyncio.sleep(0.01)
    assert uv.started, "uvicorn did not start"
    try:
        yield uv.servers[0].sockets[0].getsockname()[1]
    finally:
        uv.should_exit = True
        await task


class Service(httpx.AsyncBaseTransport):
    """Sends each request to the next replica in turn, as a Service may."""

    def __init__(self, ports: list[int]) -> None:
        self.ports = itertools.cycle(ports)
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(port=next(self.ports))
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


async def call_through_two_replicas(make_app: Callable[[], Any]) -> str:
    async with AsyncExitStack() as stack:
        ports = [await stack.enter_async_context(replica(make_app())) for _ in range(2)]
        http = await stack.enter_async_context(
            httpx.AsyncClient(transport=Service(ports), headers={"Authorization": f"Bearer {TOKEN}"})
        )
        read, write, _ = await stack.enter_async_context(
            streamable_http_client(f"http://127.0.0.1:{ports[0]}/mcp", http_client=http)
        )
        session = await stack.enter_async_context(ClientSession(read, write))
        async with asyncio.timeout(10):
            await session.initialize()
            results = [await session.call_tool("ping", {}) for _ in range(3)]
        texts = {r.content[0].text for r in results if not r.isError}  # type: ignore[union-attr]
        return ",".join(sorted(texts)) if len(texts) == 1 and len(results) == 3 else "mixed"


async def test_a_session_opened_on_one_replica_works_on_another() -> None:
    assert await call_through_two_replicas(lambda: http_app(probe(), TOKEN)) == "pong"


async def test_a_stateful_server_would_not() -> None:
    """Why the setting matters: with sessions kept by the server, the second replica answers the first one's session
    id with 404 and the client gives up (it does not hang)."""
    with pytest.raises(BaseException) as failed:
        await call_through_two_replicas(lambda: probe().streamable_http_app())
    assert not isinstance(failed.value, TimeoutError)
    if isinstance(failed.value, BaseExceptionGroup):
        assert not failed.group_contains(TimeoutError, depth=None)


class Connections:
    """ASGI wrapper that records the client address of each HTTP request: one address per TCP connection."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.seen: list[tuple[str, int]] = []

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope["method"] == "POST":
            self.seen.append(tuple(scope["client"]))  # type: ignore[arg-type]
        await self.app(scope, receive, send)


async def test_the_api_client_opens_a_connection_per_request() -> None:
    """With pooled connections every call would stay on the replica the session first reached (a Service balances
    connections, not requests). The API's client keeps none idle, so each POST arrives on a new connection.

    The servers answer with SSE streams, which the SDK client stops reading after the response it waits for, so
    httpx cannot reuse those connections anyway; with JSON responses (one setting away) it would. The test uses
    JSON responses so it holds whichever way the servers answer."""
    app = Connections(http_app(probe(json_response=True), TOKEN))
    async with AsyncExitStack() as stack:
        port = await stack.enter_async_context(replica(app))
        http = await stack.enter_async_context(
            per_request_http_client(headers={"Authorization": f"Bearer {TOKEN}"})
        )
        read, write, _ = await stack.enter_async_context(
            streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
        )
        session = await stack.enter_async_context(ClientSession(read, write))
        async with asyncio.timeout(10):
            await session.initialize()
            for _ in range(3):
                assert not (await session.call_tool("ping", {})).isError
    assert len(app.seen) >= 4  # initialize, the initialized notification, three calls
    assert len(set(app.seen)) == len(app.seen)


async def test_a_pooled_client_would_reuse_one() -> None:
    """The control: with JSON responses, a pooled client sends the same calls over kept-alive connections."""
    app = Connections(http_app(probe(json_response=True), TOKEN))
    async with AsyncExitStack() as stack:
        port = await stack.enter_async_context(replica(app))
        http = await stack.enter_async_context(
            httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"})
        )
        read, write, _ = await stack.enter_async_context(
            streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
        )
        session = await stack.enter_async_context(ClientSession(read, write))
        async with asyncio.timeout(10):
            await session.initialize()
            for _ in range(3):
                await session.call_tool("ping", {})
    assert len(set(app.seen)) < len(app.seen)
