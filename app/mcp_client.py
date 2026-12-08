"""MCP servers of this application and how to reach them (stdio subprocesses or streamable HTTP).

The gateway itself is generic and lives in :mod:`agentkit.mcp`.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from agentkit.mcp import MCPToolGateway, ToolCallError, ToolGateway
from app.config import Settings

__all__ = ["SERVERS", "MCPToolGateway", "ToolCallError", "ToolGateway", "connections_from_settings"]

SERVERS = {
    "offers": "mcp_servers.offers.server",
    "profile_kb": "mcp_servers.profile_kb.server",
    "tracker": "mcp_servers.tracker.server",
}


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
            name: {"transport": "streamable_http", "url": url, **({"headers": headers} if headers else {})}
            for name, url in urls.items()
        }
    child_env = {**os.environ, **(env or {})}
    return {
        name: {"transport": "stdio", "command": sys.executable, "args": ["-m", module], "env": child_env}
        for name, module in SERVERS.items()
    }
