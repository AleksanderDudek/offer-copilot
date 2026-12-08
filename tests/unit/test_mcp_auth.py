"""Bearer-token auth and Host-header checks of the MCP servers' HTTP transport, and the API side that sends the
token."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP

from app.config import Settings
from app.mcp_client import connections_from_settings, per_request_http_client
from mcp_servers.common import BearerAuth, http_app, transport_security


async def ok_app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 401),
        ({"Authorization": "Bearer nope"}, 401),
        ({"Authorization": "bearer t0ken-for-tests"}, 401),  # exact scheme and value
        ({"Authorization": "Bearer t0ken-for-tests"}, 200),
    ],
)
async def test_bearer_auth(headers: dict[str, str], status: int) -> None:
    app = BearerAuth(ok_app, "t0ken-for-tests")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mcp") as client:
        resp = await client.post("/mcp", headers=headers)
    assert resp.status_code == status
    if status == 401:
        assert resp.headers["www-authenticate"].startswith("Bearer") and "t0ken" not in resp.text


async def test_duplicate_headers_and_websockets_are_refused() -> None:
    app = BearerAuth(ok_app, "t0ken-for-tests")
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    good = (b"authorization", b"Bearer t0ken-for-tests")
    await app({"type": "http", "headers": [good, good]}, receive, send)
    assert sent[0]["status"] == 401
    sent.clear()
    await app({"type": "websocket", "headers": [good]}, receive, send)
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_empty_token_is_refused() -> None:
    with pytest.raises(ValueError, match="empty"):
        BearerAuth(ok_app, "")


def test_client_sends_the_token_over_http_only() -> None:
    http = connections_from_settings(
        Settings(_env_file=None, mcp_transport="streamable_http", mcp_auth_token="t0ken-for-tests")  # type: ignore[arg-type]
    )
    assert http["offers"]["headers"] == {"Authorization": "Bearer t0ken-for-tests"}
    plain = connections_from_settings(Settings(_env_file=None, mcp_transport="streamable_http"))
    assert "headers" not in plain["offers"]
    assert {c["httpx_client_factory"] for c in plain.values()} == {per_request_http_client}  # specs/014 AC4
    stdio = connections_from_settings(Settings(_env_file=None), {})
    assert stdio["offers"]["transport"] == "stdio"
    assert "httpx_client_factory" not in stdio["offers"]


def test_transport_security_from_settings() -> None:
    assert not transport_security("").enable_dns_rebinding_protection
    sec = transport_security(" mcp-offers:* , mcp-tracker:8103 ")
    assert sec.enable_dns_rebinding_protection
    assert {"127.0.0.1:*", "mcp-offers:*", "mcp-tracker:8103"} <= set(sec.allowed_hosts)


@asynccontextmanager
async def serving(token: str, allowed_hosts: str) -> AsyncIterator[str]:
    """A real FastMCP server over streamable HTTP on an ephemeral loopback port, wrapped like ``run()`` does."""
    server = FastMCP("probe")

    @server.tool()
    def ping() -> str:
        return "pong"

    server.settings.transport_security = transport_security(allowed_hosts)
    uv = uvicorn.Server(
        uvicorn.Config(http_app(server, token), host="127.0.0.1", port=0, log_level="warning")
    )
    task = asyncio.create_task(uv.serve())
    for _ in range(500):  # bounded: a server that fails to start must not hang the test
        if uv.started or task.done():
            break
        await asyncio.sleep(0.01)
    assert uv.started, "uvicorn did not start"
    port = uv.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        uv.should_exit = True
        await task


INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    },
}
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def test_http_transport_end_to_end() -> None:
    token = "t0ken-for-tests"
    async with serving(token, "mcp-probe:*") as url:
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http:
            async with (
                streamable_http_client(url, http_client=http) as (read, write, _),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await session.call_tool("ping", {})
            assert result.content[0].text == "pong"  # type: ignore[union-attr]

            # a service name from MCP_ALLOWED_HOSTS passes the Host check; anything else is refused
            named = await http.post(url, json=INIT, headers={**ACCEPT, "Host": "mcp-probe:8101"})
            assert named.status_code == 200
            rebound = await http.post(url, json=INIT, headers={**ACCEPT, "Host": "attacker.example"})
            assert rebound.status_code == 421

        async with httpx.AsyncClient() as anonymous:
            assert (await anonymous.post(url, json=INIT, headers=ACCEPT)).status_code == 401


def test_http_transport_without_token_refuses_to_start() -> None:
    env = {**os.environ, "MCP_AUTH_TOKEN": "", "TRACING_EXPORTER": "none"}
    proc = subprocess.run(
        [sys.executable, "-m", "mcp_servers.offers.server", "--transport", "http", "--host", "0.0.0.0"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode != 0 and "without MCP_AUTH_TOKEN" in proc.stderr
