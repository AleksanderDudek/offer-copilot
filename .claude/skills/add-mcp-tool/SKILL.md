---
name: add-mcp-tool
description: Add a tool to one of the Offer Copilot MCP servers following docs/mcp-standards.md, with a contract test. Use when agents need new data access or a new side effect.
---

# Add an MCP tool

1. Read `docs/mcp-standards.md` (naming, schemas, errors, versioning, limits) and the target server in
   `mcp_servers/<server>/` (`server.py` = FastMCP wiring, `service.py` = logic without MCP types).
2. Implement the logic in `service.py` as a typed function; validate inputs with Pydantic models; raise
   `ValueError` with an actionable message for bad input (the agent reads it).
3. Register it in `server.py` with `@mcp.tool()` - snake_case verb_noun name, a docstring that tells a model
   **when** to use it, typed parameters with defaults, a structured (dict / Pydantic) return value.
4. Side effects: only in `tracker` / `legacy_ats`; write an `audit_log` row; never give write tools to
   writer/reviewer nodes.
5. Tests: unit test of the service function + a contract test through a real stdio session
   (`tests/integration/test_mcp_stdio.py` style): tool listed, schema fields, happy path, error path.
6. If a graph node calls it, call through `runtime.context.tools.call(server, tool, args)` and add it to
   `FakeTools` in `tests/graph_fakes.py`.
7. Update `docs/mcp-standards.md` (tool catalogue) and the CHANGELOG.
