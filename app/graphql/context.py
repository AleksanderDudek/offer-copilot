"""Per-request GraphQL context and the error policy (specs/010).

Service errors become GraphQL errors with ``extensions.code`` and the same sentence REST returns; anything else is
masked (``MaskErrors`` in the schema) and logged."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException
from graphql import GraphQLError
from pydantic import ValidationError
from strawberry.fastapi import BaseContext
from strawberry.types import Info

from agentkit.llm.config import ConfigError
from app.api.auth import AuthError, Principal
from app.api.deps import charge
from app.audit import current_principal
from app.graphql.loaders import Loaders
from app.services.applications import ApplicationService
from app.services.errors import ServiceError
from app.services.runs import RunManager

CODES = {404: "NOT_FOUND", 409: "CONFLICT", 502: "UPSTREAM_ERROR"}  # every other service error: INVALID_INPUT


class ApiError(GraphQLError):
    """An error the caller can act on: shown with its code, never masked, not logged as a failure."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message, extensions={"code": code})


class Context(BaseContext):
    def __init__(
        self, runs: RunManager, applications: ApplicationService, principal: Principal | None
    ) -> None:
        super().__init__()
        self.runs = runs
        self.applications = applications
        self.principal = principal  # None on a WebSocket until ``connection_init`` is accepted
        self.loaders = Loaders(runs)


GqlInfo = Info[Context, None]


def validation_message(exc: ValidationError) -> str:
    """Field and reason for each problem, without the offending values (they may be offer text)."""
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
        for e in exc.errors(include_input=False)
    )


@contextmanager
def service_errors() -> Iterator[None]:
    try:
        yield
    except ServiceError as exc:
        raise ApiError(str(exc), CODES.get(exc.status, "INVALID_INPUT")) from exc
    except ConfigError as exc:
        raise ApiError(f"model configuration: {exc}", "CONFIG_ERROR") from exc
    except ValidationError as exc:
        raise ApiError(validation_message(exc), "INVALID_INPUT") from exc
    except AuthError as exc:
        raise ApiError(exc.message, "UNAUTHENTICATED" if exc.status == 401 else "FORBIDDEN") from exc
    except HTTPException as exc:
        if exc.status_code != 429:
            raise
        raise ApiError(str(exc.detail), "RATE_LIMITED") from exc


def principal_of(info: GqlInfo) -> Principal:
    principal = info.context.principal
    if principal is None:  # the transport refuses operations before connection_init; this is a second lock
        raise ApiError("not authenticated", "UNAUTHENTICATED")
    current_principal.set(principal.id)  # audit rows written by this resolver name the caller
    return principal


async def for_write(info: GqlInfo) -> Context:
    """A mutation: the caller, charged against the write budget (each mutation of a request counts)."""
    principal = principal_of(info)
    conn = info.context.request
    assert conn is not None
    with service_errors():
        await charge(conn, principal, write=True)
    return info.context


def should_mask(error: GraphQLError) -> bool:
    """Mask resolver failures that are not ``ApiError``; parse and validation errors (no original error) are the
    caller's own mistakes and stay readable."""
    original = error.original_error
    return original is not None and not isinstance(original, ApiError)
