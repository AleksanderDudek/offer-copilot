"""``/graphql`` (specs/010): HTTP queries and mutations, subscriptions over ``graphql-transport-ws``.

Access is the REST access (``check_access``): over HTTP the context is built only for an authenticated caller
(401/403/429 as REST); over a WebSocket the caller is checked when ``connection_init`` arrives, with a key from the
handshake headers or from the init payload (browsers cannot set WebSocket headers)."""

from __future__ import annotations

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
from app.graphql.schema import build_schema

PATH = "/graphql"
MAX_SUBSCRIPTIONS = 10  # per WebSocket connection


async def get_context(connection: HTTPConnection) -> Context:
    state = connection.app.state
    principal = None
    if connection.scope["type"] == "http":  # a query costs one read; each mutation also one write
        principal = await check_access(connection, write=False)
    return Context(state.runs, state.applications, principal)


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
    return Router(
        build_schema(introspection=settings.graphql_introspection),
        path=PATH,
        graphql_ide="graphiql" if local else None,  # the IDE page loads scripts from a CDN: local use only
        context_getter=get_context,
        subscription_protocols=(GRAPHQL_TRANSPORT_WS_PROTOCOL,),
        connection_init_wait_timeout=timedelta(seconds=10),
        max_subscriptions_per_connection=MAX_SUBSCRIPTIONS,
        multipart_uploads_enabled=False,
        tags=["graphql"],
    )
