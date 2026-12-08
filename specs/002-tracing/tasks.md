# 002 — Tracing: tasks

- [x] **T1** — `tracer.py` (config, provider, spans, generation, propagation, trace_url) · AC1, AC3 · `tests/unit/test_tracing.py`
- [x] **T2** — gateway `_meta` + MCP server extraction · AC2 · `test_gateway_sends_trace_context_in_meta`, `test_mcp_tool_continues_the_callers_trace`
- [x] **T3** — RunManager traces, `runs.trace_id`, `trace_url` in API and `llm_called` · AC1, AC4, AC6 · `tests/integration/test_api_e2e.py::test_run_is_one_trace_per_drive`
- [x] **T4** — Langfuse scores on decisions · AC5 · `test_langfuse_scores_payload_and_failures`, e2e
- [x] **T5** — compose: Jaeger profile, self-hosted Langfuse file; manual check against both · AC3
- [x] **T6** — docs (`docs/observability.md`, ADR 0008), CHANGELOG

## Verification
```bash
uv run pytest -q tests/unit/test_tracing.py tests/integration/test_api_e2e.py
docker compose -f deploy/observability/langfuse.compose.yml up -d   # then a run with TRACING_EXPORTER=langfuse
```
