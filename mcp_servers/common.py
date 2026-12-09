"""Shared plumbing for the three FastMCP servers: CLI (transport/host/port) and call logging."""

from __future__ import annotations

import argparse
import functools
import hmac
import inspect
import logging
import time
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from typing import Any, ParamSpec, TypeVar

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.lowlevel.server import request_ctx
from mcp.server.transport_security import TransportSecuritySettings

from agentkit.tracing import (
    TracingConfig,
    configure_tracing,
    extracted_context,
    safe_extra,
    setup_logging,
    shutdown_tracing,
    span,
)
from app.config import get_settings
from retrieval.backends import Backend, BackendConfigError, validate_backends

P = ParamSpec("P")
R = TypeVar("R")

log = logging.getLogger("mcp_servers")

_cache_status: ContextVar[str | None] = ContextVar("mcp_cache_status", default=None)


def mark_cache(status: str) -> None:
    """``hit`` / ``miss``: recorded in the log line of the tool call being handled."""
    _cache_status.set(status)


def request_meta() -> dict[str, Any]:
    """``_meta`` of the MCP request being handled (W3C ``traceparent`` lives there), or {} outside one."""
    try:
        meta = request_ctx.get().meta
    except LookupError:
        return {}
    return dict(meta.model_extra or {}) if meta is not None else {}


def logged(server: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Log every tool call (name, duration, ok/error) as one JSON line and trace it as a child of the caller's
    span (trace context from the request ``_meta``). A crash reaches the client without its text (``_masked``).
    Works for sync and async tools."""

    def deco(fn: Callable[P, R]) -> Callable[P, R]:
        name = f"mcp:{server}.{fn.__name__}"
        attrs = {"mcp.server": server, "mcp.tool": fn.__name__}
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def awrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                started = time.monotonic()
                _cache_status.set(None)
                with extracted_context(request_meta()), span(name, kind="tool", attributes=attrs):
                    try:
                        result = await fn(*args, **kwargs)
                    except ToolError as exc:
                        _log(server, fn.__name__, started, exc)
                        raise
                    except Exception as exc:
                        _log(server, fn.__name__, started, exc)
                        raise _masked(server, fn.__name__) from exc
                    _log(server, fn.__name__, started, None)
                    return result

            return awrapper  # type: ignore[return-value]

        @functools.wraps(fn)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            started = time.monotonic()
            with extracted_context(request_meta()), span(name, kind="tool", attributes=attrs):
                try:
                    result = fn(*args, **kwargs)
                except ToolError as exc:
                    _log(server, fn.__name__, started, exc)
                    raise
                except Exception as exc:
                    _log(server, fn.__name__, started, exc)
                    raise _masked(server, fn.__name__) from exc
                _log(server, fn.__name__, started, None)
                return result

        return wrapper

    return deco


def _masked(server: str, tool: str) -> ToolError:
    """What the client sees when a tool crashes: a ``ToolError`` is the tool's answer and passes as it is; any other
    exception may name a database host, a user or a path, so its text stays in this server's log."""
    return ToolError(f"{tool} failed inside the {server} server; its log has the details")


def _log(server: str, tool: str, started: float, exc: Exception | None) -> None:
    extra = {
        "server": server,
        "tool": tool,
        "ms": int((time.monotonic() - started) * 1000),
        "ok": exc is None,
    }
    if (cache := _cache_status.get()) is not None:
        extra["cache"] = cache
    if exc is not None:
        extra["error"] = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("tool call failed", extra=safe_extra(extra))
    else:
        log.info("tool call", extra=safe_extra(extra))


def make_server(name: str, instructions: str, lifespan: Any = None) -> FastMCP[Any]:
    return FastMCP(name, instructions=instructions, lifespan=lifespan)


class BearerAuth:
    """ASGI middleware for the streamable HTTP transport: every HTTP request needs ``Authorization: Bearer
    <MCP_AUTH_TOKEN>`` (compared in constant time). Service-to-service inside compose / Kubernetes, where an
    OAuth authorization server would be overkill; see docs/mcp-standards.md."""

    def __init__(self, app: Any, token: str) -> None:
        if not token:
            raise ValueError("empty MCP auth token")
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if (
            scope["type"] != "http"
        ):  # websockets are not part of the MCP transport: refuse, never pass through
            if scope["type"] == "websocket":
                await receive()  # websocket.connect
                await send({"type": "websocket.close", "code": 1008})
            return
        given = [v for k, v in scope.get("headers") or [] if k == b"authorization"]
        # exactly one header: with two, which one a proxy or framework reads is ambiguous
        if len(given) == 1 and hmac.compare_digest(given[0], self.expected):
            await self.app(scope, receive, send)
            return
        body = b'{"error":"unauthorized","detail":"missing or wrong bearer token"}'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b'Bearer realm="mcp"'),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def transport_security(allowed_hosts: str) -> TransportSecuritySettings:
    """Host-header check (DNS-rebinding protection) for a server bound beyond loopback. Clients inside the compose
    network or the cluster call it by service name (``mcp-offers:8101``), so those names must be listed in
    ``MCP_ALLOWED_HOSTS``; loopback is always accepted (published ports, port-forwards). Without the list the check
    is off and only the bearer token guards the server."""
    extra = [h.strip() for h in allowed_hosts.split(",") if h.strip()]
    if not extra:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*", *extra],
        allowed_origins=[
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
        ],  # the SDK's loopback set
    )


def http_app(server: FastMCP[Any], token: str | None) -> Any:
    """The streamable HTTP app, stateless: the API's gateway keeps one long-lived session per server, and behind a
    Kubernetes Service its requests reach any replica, which would not know a session id another replica issued.
    The servers keep no session state (no notifications, sampling or elicitation; the trace context travels in
    each request's ``_meta``), so nothing is lost."""
    server.settings.stateless_http = True
    app = server.streamable_http_app()
    return BearerAuth(app, token) if token else app


def run(server: FastMCP[Any], default_port: int, backends: Iterable[Backend] = ()) -> None:
    """``python -m mcp_servers.<name>.server [--transport stdio|http] [--host H] [--port N]``.

    ``backends``: the storage, parsing and search backends this server uses, checked before it serves (it opens
    them on the first tool call, too late to report a missing setting)."""
    settings = get_settings()
    parser = argparse.ArgumentParser(description=f"MCP server: {server.name}")
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument("--host", default=settings.mcp_host)
    parser.add_argument("--port", type=int, default=default_port)
    args = parser.parse_args()
    server.settings.host = args.host
    server.settings.port = args.port
    if args.host not in LOOPBACK:
        server.settings.transport_security = transport_security(settings.mcp_allowed_hosts)
    try:
        modes = validate_backends(backends, blob_store=settings.blob_store)
    except BackendConfigError as exc:
        raise SystemExit(f"mcp-{server.name}: {exc}") from exc
    setup_logging(settings.log_level, settings.log_json)
    if modes:
        log.info("backends", extra={"server": server.name, "backends": modes})
    configure_tracing(TracingConfig.from_env(service_name=f"mcp-{server.name}"))
    try:
        if args.transport == "stdio":
            server.run(transport="stdio")
            return
        token = settings.mcp_auth_token.get_secret_value() if settings.mcp_auth_token else None
        if token is None and args.host not in LOOPBACK:
            # fail closed: without a token any client that reaches the port could call tools (tracker writes)
            raise SystemExit(
                f"refusing to serve MCP over HTTP on {args.host} without MCP_AUTH_TOKEN; set it in .env, e.g. "
                '`python -c "import secrets; print(secrets.token_urlsafe(32))"` (docs/mcp-standards.md)'
            )
        # log_config=None: keep the JSON logging set up above instead of uvicorn's own plain handlers
        uvicorn.run(
            http_app(server, token), host=args.host, port=args.port, log_level="warning", log_config=None
        )
    finally:
        shutdown_tracing()
