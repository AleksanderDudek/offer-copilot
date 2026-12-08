"""specs/010 review: error masking, key parsing, security headers and detail loading (no database)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from graphql import GraphQLError
from strawberry.schema.exceptions import InvalidOperationTypeError
from strawberry.types.graphql import OperationType

from app.api.auth import presented_key
from app.api.headers import SecurityHeaders
from app.graphql.context import ApiError, should_mask
from app.graphql.loaders import run_details
from app.services.errors import NotFoundError


def test_should_mask_resolver_failures_but_not_caller_mistakes() -> None:
    variable = GraphQLError("Variable '$input' got invalid value ['Anna']", original_error=GraphQLError("x"))
    assert not should_mask(variable)  # before execution, graphql-core's own: readable, never logged
    transport = GraphQLError(
        "queries are not allowed", original_error=InvalidOperationTypeError(OperationType.QUERY)
    )
    assert not should_mask(transport)
    assert not should_mask(GraphQLError("Syntax Error"))  # no original error at all
    assert not should_mask(ApiError("run not found", "NOT_FOUND"))
    assert not should_mask(GraphQLError("x", path=["run"], original_error=ApiError("gone", "NOT_FOUND")))
    assert should_mask(GraphQLError("boom", path=["runs"], original_error=RuntimeError("password=1")))
    assert should_mask(GraphQLError("boom", original_error=RuntimeError("no path, not graphql-core's")))


def test_presented_key_reads_only_string_key_fields_first_value_wins() -> None:
    assert presented_key({"x-api-key": ["k"], "Authorization": 5}) == ""
    assert presented_key({"payload": "x" * 10, "X-Api-Key": " k "}) == "k"
    assert presented_key({"authorization": "Bearer abc", "x-api-key": "other"}) == "abc"


class _Pairs(dict[str, Any]):
    """Header pairs with repeats, as Starlette's ``Headers.items()`` gives them."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        super().__init__()
        self.pairs = pairs

    def items(self) -> Any:  # type: ignore[override]
        return self.pairs


def test_presented_key_with_repeated_headers() -> None:
    assert presented_key(_Pairs([("x-api-key", "a"), ("X-API-Key", "b")])) == "a"


async def test_security_headers_on_every_response_without_overriding() -> None:
    app = FastAPI()

    @app.get("/plain")
    async def plain() -> PlainTextResponse:
        return PlainTextResponse("<svg onload=alert(1)>")

    @app.get("/own")
    async def own() -> PlainTextResponse:
        return PlainTextResponse("x", headers={"X-Frame-Options": "SAMEORIGIN"})

    app.add_middleware(SecurityHeaders)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/plain")
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["content-security-policy"] == "frame-ancestors 'none'"
        assert r.headers["referrer-policy"] == "same-origin"
        assert (await c.get("/own")).headers.get_list("x-frame-options") == ["SAMEORIGIN"]
        assert (await c.get("/missing")).headers["x-frame-options"] == "DENY"


class _Runs:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0

    async def get(self, run_id: str) -> dict[str, Any]:
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0.01)
        self.active -= 1
        if run_id == "gone":
            raise NotFoundError("run not found")
        if run_id == "broken":
            raise RuntimeError("checkpoint unreadable")
        return {"run_id": run_id}


async def test_run_details_bill_first_isolate_failures_and_share_the_slots() -> None:
    runs, billed = _Runs(), []

    async def charge(n: int) -> None:
        billed.append(n)

    slots = asyncio.Semaphore(2)
    ids = ["a", "gone", "broken", "b", "c"]
    out = await run_details(runs, ids, slots, charge)  # type: ignore[arg-type]
    assert billed == [5]
    assert out[0] == {"run_id": "a"} and out[1] is None and out[3] == {"run_id": "b"}
    assert isinstance(out[2], RuntimeError)  # only its own key fails
    assert runs.peak == 2

    async def spent(n: int) -> None:
        raise ApiError("too many requests", "RATE_LIMITED")

    with pytest.raises(ApiError):
        await run_details(runs, ["a"], slots, spent)  # type: ignore[arg-type]
