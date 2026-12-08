"""Per-request GraphQL context and the error policy (specs/010).

Service errors become GraphQL errors with ``extensions.code`` and the same sentence REST returns; anything else is
masked (``MaskErrors`` in the schema) and logged."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import HTTPException
from graphql import GraphQLError
from pydantic import BaseModel, ValidationError
from strawberry.extensions import SchemaExtension
from strawberry.fastapi import BaseContext
from strawberry.schema.exceptions import CannotGetOperationTypeError, InvalidOperationTypeError
from strawberry.types import Info

from agentkit.llm.config import ConfigError
from app.api.auth import Principal
from app.api.deps import charge
from app.audit import current_principal
from app.graphql.loaders import Loaders
from app.services.applications import ApplicationService
from app.services.errors import ServiceError
from app.services.runs import RunManager

CODES = {404: "NOT_FOUND", 409: "CONFLICT", 502: "UPSTREAM_ERROR"}  # every other service error: INVALID_INPUT
# A run detail reads the run row and deserialises its checkpoint: every 10 of them in one operation cost one more
# read on top of the request's own (REST charges one read per `GET /runs/{id}`).
DETAILS_PER_READ = 10


class ApiError(GraphQLError):
    """An error the caller can act on: shown with its code, never masked, not logged as a failure."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message, extensions={"code": code})


class Context(BaseContext):
    """One per HTTP request, one per WebSocket connection (shared by its subscriptions)."""

    def __init__(
        self,
        runs: RunManager,
        applications: ApplicationService,
        principal: Principal | None,
        detail_slots: asyncio.Semaphore,
    ) -> None:
        super().__init__()
        self.runs = runs
        self.applications = applications
        self.principal = principal  # None on a WebSocket until ``connection_init`` is accepted
        self.detail_slots = detail_slots
        self.loaders = self.new_loaders()

    def new_loaders(self) -> Loaders:
        """Fresh DataLoader caches: an operation never sees what an earlier one loaded."""
        return Loaders(self.runs, self.detail_slots, self.charge_details)

    async def charge_details(self, count: int) -> None:
        conn, principal = self.request, self.principal
        if conn is None or principal is None or count <= 0:
            return
        with service_errors():
            await charge(conn, principal, write=False, cost=math.ceil(count / DETAILS_PER_READ))


class FreshLoaders(SchemaExtension):
    """Every operation starts with empty loader caches (a WebSocket context outlives many operations)."""

    def on_operation(self) -> Iterator[None]:
        context = self.execution_context.context
        if isinstance(context, Context):
            context.loaders = context.new_loaders()
        yield


GqlInfo = Info[Context, None]


def validation_message(exc: ValidationError) -> str:
    """Field and reason for each problem, without the offending values (they may be offer text)."""
    return "; ".join(
        f"{'.'.join(str(p) for p in e['loc']) or 'input'}: {e['msg']}"
        for e in exc.errors(include_input=False)
    )


def parse[M: BaseModel](model: type[M], data: dict[str, Any]) -> M:
    """The caller's arguments through a REST request model: a validation error is theirs (INVALID_INPUT). Only
    this step maps ``ValidationError``; one raised later by a service is an internal failure (masked, logged)."""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ApiError(validation_message(exc), "INVALID_INPUT") from exc


def parse_value[T](validate: Callable[[Any], T], value: Any) -> T:
    """``parse`` for one value (``TypeAdapter(...).validate_python``)."""
    try:
        return validate(value)
    except ValidationError as exc:
        raise ApiError(validation_message(exc), "INVALID_INPUT") from exc


@contextmanager
def service_errors() -> Iterator[None]:
    try:
        yield
    except ServiceError as exc:
        raise ApiError(str(exc), CODES.get(exc.status, "INVALID_INPUT")) from exc
    except ConfigError as exc:
        raise ApiError(f"model configuration: {exc}", "CONFIG_ERROR") from exc
    except HTTPException as exc:  # ``charge``: the read or write budget is spent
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


# Raised before execution by graphql-core (syntax, validation, a variable that does not fit its type) or by
# Strawberry (an operation type the transport refuses): the caller's own mistake.
CALLER_MISTAKES = (GraphQLError, InvalidOperationTypeError, CannotGetOperationTypeError)


def should_mask(error: GraphQLError) -> bool:
    """Mask failures inside resolvers that are not ``ApiError`` (they are logged). Errors before execution have no
    path: those of graphql-core and of the transport stay readable and are not logged (a variable error quotes the
    value, which may be offer text). Anything else without a path is masked too."""
    original = error.original_error
    if original is None or isinstance(original, ApiError):
        return False
    return not (error.path is None and isinstance(original, CALLER_MISTAKES))
