# 002 — Tracing: design

## Context
`agentkit.tracing` had run-scoped events and JSON logging. ADR 0008 chose OpenTelemetry.

## Approach
- `agentkit/tracing/tracer.py`: process-owned `TracerProvider` (`configure_tracing`), `TracingConfig.from_env`,
  `trace_scope` (new root span with trace-level attributes copied onto every span), `span`, `record_generation`
  (post-hoc span from the usage record: start = end − latency), `inject_context` / `extracted_context` (W3C),
  `trace_url`.
- Exporters: OTLP/HTTP to Langfuse (`/api/public/otel`, Basic auth) or any endpoint; console (stderr); none.
- Wiring: `RunManager._drive` → `trace_scope(run|run.resume|run.retry, session_id=run_id)` and `runs.trace_id`;
  `traced` node wrapper → `node:<name>`; `MCPToolGateway.call` → `tool:<server>.<tool>` + `meta=inject_context()`;
  `mcp_servers.common.logged` → `extracted_context(request _meta)` + `mcp:<server>.<tool>`; `record_usage` →
  `record_generation`; `current_trace_id()` reads the active span.
- `agentkit/tracing/langfuse.py`: `LangfuseScores` (REST `POST /api/public/scores`), used by `RunManager.resume`.

## Interfaces
- `configure_tracing(config=None, *, exporter=None) -> TracingConfig`, `shutdown_tracing()`
- `trace_scope(name, *, session_id, user_id, tags, metadata, kind) -> ContextManager[Span]`
- `span(name, *, kind, attributes) -> ContextManager[Span]`
- `inject_context() -> dict[str, str]`, `extracted_context(carrier) -> ContextManager[None]`
- `trace_url(trace_id, config=None) -> str | None`
- `LangfuseScores(config).score(name, value, *, data_type, trace_id=None, session_id=None, comment=None) -> str | None`

## Data
`runs.trace_id` (migration 004). Env: `TRACING_EXPORTER`, `LANGFUSE_*`, `OTEL_EXPORTER_OTLP_*`, `TRACE_URL_TEMPLATE`.

## Alternatives considered
See ADR 0008 (LangChain callbacks; Langfuse SDK as tracing API).

## Risks and mitigations
- Exporter outage slows the app → `BatchSpanProcessor` (async export, bounded queue), 10 s timeout.
- Sensitive data in traces → spans carry ids, names and numbers only; no prompt or offer text.
