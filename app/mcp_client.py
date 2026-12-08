"""MCP servers of this application and how to reach them (stdio subprocesses or streamable HTTP).

The gateway itself is generic and lives in :mod:`agentkit.mcp`.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import httpx

from agentkit.mcp import MCPToolGateway, ToolCallError, ToolGateway
from app.config import Settings

__all__ = [
    "SERVERS",
    "MCPToolGateway",
    "ToolCallError",
    "ToolGateway",
    "connections_from_settings",
    "per_request_http_client",
]

SERVERS = {
    "offers": "mcp_servers.offers.server",
    "profile_kb": "mcp_servers.profile_kb.server",
    "tracker": "mcp_servers.tracker.server",
}


def per_request_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
) -> httpx.AsyncClient:
    """The MCP SDK's HTTP client (same timeouts), but keeping no idle connection: each request opens its own.

    The API is the MCP servers' only client and its gateway holds one session per server for the process's life.
    Behind a Kubernetes Service, connections are balanced, not requests, so reused connections would keep every
    call on the replicas the API reached first and a replica the autoscaler adds would get none (specs/014 AC4).
    A new connection inside the cluster costs far less than the tool call it carries."""
    return httpx.AsyncClient(
        headers=headers,
        timeout=timeout or httpx.Timeout(30.0, read=300.0),
        auth=auth,
        limits=httpx.Limits(max_keepalive_connections=0),
    )


def connections_from_settings(settings: Settings, env: dict[str, str] | None = None) -> dict[str, Any]:
    if settings.mcp_transport == "streamable_http":
        urls = {
            "offers": settings.mcp_offers_url,
            "profile_kb": settings.mcp_profile_kb_url,
            "tracker": settings.mcp_tracker_url,
        }
        headers = (
            {"Authorization": f"Bearer {settings.mcp_auth_token.get_secret_value()}"}
            if settings.mcp_auth_token
            else None
        )
        return {
            name: {
                "transport": "streamable_http",
                "url": url,
                "httpx_client_factory": per_request_http_client,
                **({"headers": headers} if headers else {}),
            }
            for name, url in urls.items()
        }
    child_env = {**os.environ, **(env or {})}
    return {
        name: {"transport": "stdio", "command": sys.executable, "args": ["-m", module], "env": child_env}
        for name, module in SERVERS.items()
    }
