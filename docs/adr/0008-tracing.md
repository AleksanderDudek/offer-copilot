---
status: accepted
date: 2026-12-08
---

# 0008 — Vendor-neutral tracing on OpenTelemetry; Langfuse through its OTLP endpoint

## Context and problem statement
Spec §10 asks for traces of every run with nested node, tool and LLM spans, tokens, cost and prompt versions;
Langfuse is the primary backend, other backends (OTLP, LangSmith) must be possible.

## Decision drivers
- one trace end to end (API → graph → MCP servers in other processes)
- no hard dependency on one vendor; no vendor SDK in the hot path
- testable without a backend

## Considered options
1. LangChain callback handlers per vendor (Langfuse `CallbackHandler`, LangSmith tracer)
2. Langfuse Python SDK (OTel-based) as the tracing API
3. Plain OpenTelemetry SDK spans with Langfuse attributes; Langfuse is just an OTLP endpoint

## Decision outcome
Chosen: **3**. `agentkit.tracing.tracer` creates run → node → tool / generation spans with `langfuse.*` and
`gen_ai.*` attributes. `TRACING_EXPORTER=langfuse` exports OTLP/HTTP to `<LANGFUSE_BASE_URL>/api/public/otel`
with Basic auth; `otlp` to any collector/Jaeger/Tempo; `console`; `none`. Each drive of a run (start, resume,
retry) is one trace, grouped by `session.id = run_id`. The W3C `traceparent` travels to MCP servers in the
request `_meta`, so server spans join the caller's trace. LLM generations are recorded from the usage record
(start = end − latency), so every model call is traced from one place.

Verified against self-hosted Langfuse 4.94 (`deploy/observability/langfuse.compose.yml`): observations arrive
with type (AGENT/TOOL/GENERATION), parent links, session, model, usage incl. cache tokens, cost, prompt
name/version. Langfuse v4 runs in "events_only" mode: read traces with `GET /api/public/v2/observations`.

### Consequences
- Good: one implementation for every backend; tests use the in-memory exporter; no Langfuse SDK dependency.
- Bad / trade-off: Langfuse-only features use its REST API directly — scores (`agentkit/tracing/langfuse.py`,
  `POST /api/public/scores`); prompt/dataset sync would follow the same pattern.
- LangChain tool calls made inside bounded agent loops (`langchain_tools`) do not carry `_meta`; only
  gateway `call()`s propagate context to the MCP server.

## Links
- docs/spec.md §10 · `agentkit/tracing/` · docs/observability.md · specs/002-tracing
