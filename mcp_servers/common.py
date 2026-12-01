"""Shared plumbing for the three FastMCP servers: CLI (transport/host/port) and call logging."""

from __future__ import annotations

import argparse
import functools
import inspect
import logging
import time
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from app.config import get_settings
from app.observability import safe_extra, setup_logging

P = ParamSpec("P")
R = TypeVar("R")

log = logging.getLogger("mcp_servers")


def logged(server: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Log every tool call (name, duration, ok/error) as one JSON line. Works for sync and async tools."""

    def deco(fn: Callable[P, R]) -> Callable[P, R]:
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def awrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                started = time.monotonic()
                try:
                    result = await fn(*args, **kwargs)
                except Exception as exc:
                    _log(server, fn.__name__, started, exc)
                    raise
                _log(server, fn.__name__, started, None)
                return result

            return awrapper  # type: ignore[return-value]

        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            started = time.monotonic()
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                _log(server, fn.__name__, started, exc)
                raise
            _log(server, fn.__name__, started, None)
            return result

        return wrapper

    return deco


def _log(server: str, tool: str, started: float, exc: Exception | None) -> None:
    extra = {
        "server": server,
        "tool": tool,
        "ms": int((time.monotonic() - started) * 1000),
        "ok": exc is None,
    }
    if exc is not None:
        extra["error"] = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("tool call failed", extra=safe_extra(extra))
    else:
        log.info("tool call", extra=safe_extra(extra))


def make_server(name: str, instructions: str, lifespan: Any = None) -> FastMCP[Any]:
    return FastMCP(name, instructions=instructions, lifespan=lifespan)


def run(server: FastMCP[Any], default_port: int) -> None:
    """``python -m mcp_servers.<name>.server [--transport stdio|http] [--host H] [--port N]``."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description=f"MCP server: {server.name}")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default=settings.mcp_host)
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args()
    server.settings.host = args.host
    server.settings.port = args.port
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        # Inside the compose network clients reach us as e.g. "mcp-offers:8101". DNS-rebinding protection
        # guards browsers on localhost; here the port is never published outside the internal network.
        server.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    setup_logging(settings.log_level, settings.log_json)
    server.run(transport="stdio" if args.transport == "stdio" else "streamable-http")
