# Blueprint: data access only through MCP

## Problem

An agent that imports a database driver or an HTTP client can read and change anything its process can. Each new
data source becomes agent code, permissions are whatever the process has, and a prompt injection in a document has
a direct path to a side effect. Reviews cannot tell what an agent is able to do without reading all of it.

## Shape

- **Every source and every side effect is a tool** on an MCP server: typed input and output schemas, errors
  written for the model, untrusted content marked as such, writes idempotent where they can be.
- **Agents get a gateway, nothing else.** Besides the model layer and tracing, the only way out of an agent is a
  tool gateway; an architecture test proves it from the imports, including imports hidden behind a helper.
- **Tools per role.** An agent receives the tools its job needs: the writer and the reviewer get no write tools;
  writes happen after a human decision and are audited.
- **Results are checked.** Each tool result is validated against the tool's output schema before an agent sees it.
- **Transports for the deployment.** stdio on a laptop; streamable HTTP with a bearer token and a host allow-list in
  a cluster, with a new connection per request so a load balancer spreads the calls.
- **Legacy systems behind an adapter.** A server translates an old system (files, SOAP, a database) into tools, so
  agents never learn its shape.

## In this repository

- The gateway: `code: agentkit/mcp/gateway.py::ToolGateway` (the protocol agents see) and
  `code: agentkit/mcp/gateway.py::MCPToolGateway`; schema checks in
  `code: agentkit/mcp/validation.py::cache_output_validators`.
- The servers: `dir: mcp_servers` (offers, profile knowledge base, tracker, legacy ATS), built on
  `code: mcp_servers/common.py::make_server`, with `code: mcp_servers/common.py::logged` around every tool and
  `code: mcp_servers/common.py::BearerAuth` on HTTP.
- The API's client: `code: app/mcp_client.py::per_request_http_client`.
- The rules: `doc: docs/mcp-standards.md`; decisions `doc: docs/adr/0001-mcp-only-data-access.md`,
  `doc: docs/adr/0014-cache-in-mcp-servers.md` and `doc: docs/adr/0016-legacy-ats-adapter.md`.
- The check: `code: tests/unit/test_architecture.py::FORBIDDEN` and `code: tests/unit/test_architecture.py::SANCTIONED`.

## Reuse

1. Take `dir: agentkit/mcp` and `code: mcp_servers/common.py` (server factory, logging and error masking, bearer
   auth, transport security).
2. Put each source behind a server and each operation behind a tool, following `doc: docs/mcp-standards.md`; the
   `doc: .claude/skills/add-mcp-tool/SKILL.md` skill walks through one tool with its contract test.
3. Give agents a `ToolGateway`, and adapt the architecture test's two lists: the modules that may leave the process
   and the libraries that open a socket or a database connection.
4. Run the servers locally with `cmd: docker compose up -d` or attach them to a coding agent through `.mcp.json`.

## Tests

- Agents use only the gateway: `test: tests/unit/test_architecture.py::test_graph_nodes_reach_data_and_network_only_through_mcp`,
  `test: tests/unit/test_architecture.py::test_the_import_check_sees_a_forbidden_import_behind_a_helper`.
- Results are validated: `test: tests/unit/test_mcp_validation.py::test_a_schema_is_checked_and_compiled_once`.
- Errors reach the model without internals: `test: tests/unit/test_mcp_errors.py::test_a_crash_is_masked_and_a_refusal_is_not`.
- HTTP auth: `test: tests/unit/test_mcp_auth.py::test_bearer_auth`.
- Writes are audited: `test: tests/integration/test_tracker.py::test_tracker_changes_are_audited`.
- Resilience and scaling: `test: tests/integration/test_mcp_stdio.py::test_concurrent_reconnects_are_coalesced`,
  `test: tests/unit/test_mcp_http_replicas.py::test_the_api_client_opens_a_connection_per_request`.

## Pitfalls

- **A session belongs to the task that opened it** (DECISIONS 28): anyio cancel scopes must exit in the task that
  entered them, so request handlers and fixtures only use a session and signal reconnects.
- **Reconnects must be coalesced** (DECISIONS 36): five calls on one broken session should cause one reconnect,
  and a protocol error none.
- **Service-to-service auth can stay simple** (DECISIONS 38): one bearer token plus a host allow-list inside one
  deployment; OAuth resource-server mode once third parties call the server.
- **Validation can dominate CPU** (DECISIONS 58): an SDK that compiles a schema validator per call made it most of a
  run's CPU; compile once per schema, never skip validation.
- **A tool's exception text reaches the model** (DECISIONS 62): mask anything that is not an error written for the
  model; keep a short, cut message in logs.
- **Pooled connections defeat a Kubernetes Service** (DECISIONS 63): it balances connections, not requests, so a
  new replica gets no traffic unless each request opens its own.
