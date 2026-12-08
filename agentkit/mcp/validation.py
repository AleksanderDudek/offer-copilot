"""Validate MCP tool results with a validator compiled once per output schema.

mcp 1.30's ``ClientSession.call_tool`` checks every structured result with ``jsonschema.validate``, which first
validates the tool's output schema against the JSON Schema metaschema and then compiles a fresh validator: 1-4 ms
of CPU per tool call, the largest single cost of a run in the API process under load
(``docs/reports/load-test.md``). mcp 2.x caches the compiled validator per tool
(``ClientSession._output_schema_validator``); ``cache_output_validators`` backports that to the 1.x session the
gateway holds, with the same checks and the same error messages. Remove it when the project moves to mcp 2.
"""

from __future__ import annotations

import logging
from typing import Any

from jsonschema import SchemaError
from jsonschema.exceptions import best_match
from jsonschema.validators import validator_for
from mcp import ClientSession
from mcp.types import CallToolResult
from referencing import Registry
from referencing.exceptions import Unresolvable

log = logging.getLogger(__name__)


def cache_output_validators(session: ClientSession) -> None:
    """Make ``session.call_tool`` validate structured results with validators compiled once per schema.

    As in the SDK, a result without structured content, a result the schema rejects, an invalid schema and a
    ``$ref`` that does not resolve inside the schema all raise ``RuntimeError``; a schema that fails its check is
    never cached, so it fails on every call.
    """
    compiled: dict[str, tuple[dict[str, Any], Any]] = {}

    def validator(name: str, schema: dict[str, Any]) -> Any:
        hit = compiled.get(name)
        if hit is not None and hit[0] is schema:  # list_tools() stores a new schema object: compile it again
            return hit[1]
        cls = validator_for(schema)
        try:
            cls.check_schema(schema)
        except SchemaError as e:
            raise RuntimeError(f"Invalid schema for tool {name}: {e}") from e
        # an explicit empty registry: $refs resolve within the schema document and the bundled metaschemas
        compiled[name] = (schema, cls(schema, registry=Registry()))
        return compiled[name][1]

    async def validate_tool_result(name: str, result: CallToolResult) -> None:
        schemas = session._tool_output_schemas
        if name not in schemas:
            await session.list_tools()  # refresh the schema cache, as the SDK does
        if name not in schemas:
            log.warning(f"Tool {name} not listed by server, cannot validate any structured content")
            return
        schema = schemas[name]
        if schema is None:
            return
        if result.structuredContent is None:
            raise RuntimeError(f"Tool {name} has an output schema but did not return structured content")
        try:
            error = best_match(validator(name, schema).iter_errors(result.structuredContent))
        except Unresolvable as e:
            raise RuntimeError(f"Invalid schema for tool {name}: {e}") from e
        if error is not None:
            raise RuntimeError(f"Invalid structured content returned by tool {name}: {error}") from error

    session._validate_tool_result = validate_tool_result  # type: ignore[method-assign]
