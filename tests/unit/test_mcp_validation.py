"""The gateway's MCP sessions validate tool results with a validator compiled once per output schema (a backport of
mcp 2.x, see agentkit/mcp/validation.py): the same outcome and messages as the SDK's own check, without checking
the schema against the metaschema on every call."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

import anyio
import pytest
from mcp import ClientSession
from mcp.types import CallToolResult, TextContent

import agentkit.mcp.validation as validation
from agentkit.mcp.validation import cache_output_validators

SCHEMA = {
    "type": "object",
    "properties": {"hits": {"type": "array", "items": {"$ref": "#/$defs/Hit"}}},
    "required": ["hits"],
    "$defs": {
        "Hit": {
            "type": "object",
            "properties": {"chunk_id": {"type": "string"}, "score": {"type": "number"}},
            "required": ["chunk_id", "score"],
        }
    },
}
INVALID_SCHEMA = {"type": "object", "properties": {"x": {"type": 12}}}
DANGLING_REF = {"type": "object", "properties": {"x": {"$ref": "#/$defs/Missing"}}}
# never fetched: the empty registry resolves $refs inside the schema only (no network, as in the SDK)
REMOTE_REF = {"type": "object", "properties": {"x": {"$ref": "https://schemas.example.com/x.json"}}}


@contextlib.contextmanager
def session(schemas: dict[str, dict[str, Any] | None]) -> Iterator[ClientSession]:
    """A client session that is never connected: validation only reads its cached output schemas."""
    send, receive = anyio.create_memory_object_stream[Any](1)
    s = ClientSession(receive, send)
    s._tool_output_schemas = dict(schemas)
    try:
        yield s
    finally:
        send.close()
        receive.close()


def result(structured: dict[str, Any] | None) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text="{}")], structuredContent=structured)


async def outcome(s: ClientSession, name: str, res: CallToolResult) -> str | None:
    try:
        await s._validate_tool_result(name, res)
    except RuntimeError as exc:
        return str(exc)
    return None


CASES = [
    ("search", SCHEMA, {"hits": [{"chunk_id": "c1", "score": 0.9}]}),
    ("search", SCHEMA, {"hits": []}),
    ("search", SCHEMA, {"hits": [{"chunk_id": "c1"}]}),  # a nested required field missing
    ("search", SCHEMA, {"hits": "nope"}),
    ("search", SCHEMA, {}),
    ("search", SCHEMA, None),  # no structured content at all
    ("broken", INVALID_SCHEMA, {"x": 1}),
    ("dangling", DANGLING_REF, {"x": 1}),
    ("remote", REMOTE_REF, {"x": 1}),
    ("free", None, {"anything": True}),  # a tool without an output schema
]


def test_the_sdk_still_has_the_hook_we_replace() -> None:
    """If this fails the SDK changed (mcp 2 caches validators itself): drop agentkit/mcp/validation.py."""
    assert callable(ClientSession._validate_tool_result)
    with session({}) as s:
        assert s._tool_output_schemas == {}


@pytest.mark.parametrize(("name", "schema", "structured"), CASES)
async def test_same_outcome_and_message_as_the_sdk(
    name: str, schema: dict[str, Any] | None, structured: dict[str, Any] | None
) -> None:
    with session({name: schema}) as sdk, session({name: schema}) as ours:
        cache_output_validators(ours)
        expected = await outcome(sdk, name, result(structured))
        assert await outcome(ours, name, result(structured)) == expected
        assert await outcome(ours, name, result(structured)) == expected  # and again, from the cache


async def test_a_schema_is_checked_and_compiled_once(monkeypatch: pytest.MonkeyPatch) -> None:
    compiled: list[str] = []
    real = validation.validator_for

    def counting(schema: dict[str, Any]) -> Any:
        compiled.append(str(schema.get("type")))
        return real(schema)

    monkeypatch.setattr(validation, "validator_for", counting)
    with session({"search": SCHEMA}) as s:
        cache_output_validators(s)
        for _ in range(50):
            assert await outcome(s, "search", result({"hits": []})) is None
        assert len(compiled) == 1

        # list_tools() replaces the schema: the new one is compiled and enforced
        s._tool_output_schemas["search"] = {"type": "object", "required": ["total"]}
        message = await outcome(s, "search", result({"hits": []}))
        assert message is not None and "'total' is a required property" in message
        assert len(compiled) == 2


async def test_an_invalid_schema_fails_every_call_and_is_never_cached() -> None:
    with session({"broken": INVALID_SCHEMA}) as s:
        cache_output_validators(s)
        for _ in range(2):
            message = await outcome(s, "broken", result({"x": 1}))
            assert message is not None and message.startswith("Invalid schema for tool broken")


async def test_a_tool_the_server_does_not_list_is_not_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    """As in the SDK: the schemas are refreshed once, then a tool still not listed passes with a warning."""
    refreshed: list[str] = []
    with session({}) as sdk, session({}) as ours:
        cache_output_validators(ours)
        for s in (sdk, ours):

            async def list_tools(s: ClientSession = s) -> None:
                refreshed.append(type(s).__name__)

            monkeypatch.setattr(s, "list_tools", list_tools)
            assert await outcome(s, "unknown", result({"x": 1})) is None
    assert len(refreshed) == 2
