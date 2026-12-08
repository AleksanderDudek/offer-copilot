---
status: accepted
date: 2026-12-08
---

# 0001 — Agents reach data and the network only through MCP tools

## Context and problem statement
Graph nodes need the candidate's knowledge base, job boards and the application tracker. Letting nodes query Postgres or call HTTP directly would mix orchestration with I/O, bypass auditing and make prompt-injected behaviour (e.g. an offer asking to fetch a URL) much harder to contain.

## Decision drivers
- least privilege per agent
- one place for allowlists, limits, logging and tracing
- servers reusable from Claude Desktop/Code and other runtimes

## Considered options
1. Direct DB/HTTP access from nodes
2. MCP servers behind a gateway (`ToolGateway`)
3. LangChain tools defined in-process

## Decision outcome
Chosen: **MCP servers behind a gateway**. Every side effect is a named tool call with a schema, an allowlist where relevant, a `tool_called` event and a span. Writer and reviewer get no write tools; the tracker is written only after human approval. The servers run as stdio subprocesses in tests and as streamable-HTTP services in compose/Kubernetes.

### Consequences
- Bad / trade-off: Extra hop per call (sub-millisecond over stdio, ~1 ms over HTTP); servers must be kept in sync with the tools the graph expects (contract tests).

## Links
- docs/spec.md §4, §8 · `agentkit/mcp/gateway.py`, `mcp_servers/`
