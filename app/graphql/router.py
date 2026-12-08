"""``/graphql`` (specs/010): HTTP queries and mutations, subscriptions over ``graphql-transport-ws``.

Access is the REST access (``check_access``): over HTTP the context is built only for an authenticated caller
(401/403/429 as REST); over a WebSocket the caller is checked when ``connection_init`` arrives, with a key from the
handshake headers or from the init payload (browsers cannot set WebSocket headers)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from strawberry.exceptions import ConnectionRejectionError
from strawberry.fastapi import GraphQLRouter
from strawberry.subscriptions import GRAPHQL_TRANSPORT_WS_PROTOCOL
from strawberry.types.unset import UNSET, UnsetType

from app.api.auth import ApiKeyAuthenticator, AuthError, LocalAuthenticator, Principal, presented_key
from app.api.deps import check_access
from app.config import Settings
from app.graphql.context import Context
from app.graphql.loaders import DETAIL_CONCURRENCY
from app.graphql.schema import build_schema

PATH = "/graphql"
MAX_SUBSCRIPTIONS = 10  # per WebSocket connection
INIT_TIMEOUT = timedelta(seconds=5)  # an idle socket without connection_init is closed (4408)


async def get_context(connection: HTTPConnection) -> Context:
    state = connection.app.state
    principal = None
    if (
        connection.scope["type"] == "http"
    ):  # a request costs one read (more for many run details); a mutation a write
        principal = await check_access(connection, write=False)
    slots = getattr(state, "graphql_detail_slots", None)
    if slots is None:  # one per app, made inside its event loop
        slots = state.graphql_detail_slots = asyncio.Semaphore(DETAIL_CONCURRENCY)
    return Context(state.runs, state.applications, principal, slots)


class Router(GraphQLRouter[Context, None]):
    async def on_ws_connect(self, context: Context) -> UnsetType | dict[str, object] | None:
        ws = context.request
        assert ws is not None
        params = context.connection_params if isinstance(context.connection_params, dict) else {}
        authenticator = ws.app.state.authenticator
        presented = presented_key(params)

        def from_payload() -> Principal:
            assert isinstance(authenticator, ApiKeyAuthenticator)
            return authenticator.check_key(presented)

        use_payload = bool(presented) and isinstance(authenticator, ApiKeyAuthenticator)
        try:
            context.principal = await check_access(
                ws, write=False, authenticate=from_payload if use_payload else None
            )
        except AuthError as exc:
            raise ConnectionRejectionError({"message": exc.message}) from exc
        except HTTPException as exc:  # too many attempts / requests
            raise ConnectionRejectionError({"message": str(exc.detail)}) from exc
        ack: UnsetType = UNSET  # connection_ack without a payload
        return ack


def graphql_router(settings: Settings, authenticator: Any) -> Router:
    local = isinstance(authenticator, LocalAuthenticator)
    # schema introspection: on in local mode, off with API keys unless GRAPHQL_INTROSPECTION says otherwise
    introspection = local if settings.graphql_introspection is None else settings.graphql_introspection
    return Router(
        build_schema(introspection=introspection),
        path=PATH,
        graphql_ide="graphiql" if local else None,  # the IDE page loads scripts from a CDN: local use only
        context_getter=get_context,
        # POST only: a GET query can be sent cross-site by any page (an <img>) and spend the user's read budget
        allow_queries_via_get=False,
        subscription_protocols=(GRAPHQL_TRANSPORT_WS_PROTOCOL,),
        connection_init_wait_timeout=INIT_TIMEOUT,
        max_subscriptions_per_connection=MAX_SUBSCRIPTIONS,
        multipart_uploads_enabled=False,
        tags=["graphql"],
    )
