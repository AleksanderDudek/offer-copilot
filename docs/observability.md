# Observability: traces, logs, feedback

Every run is traced with OpenTelemetry (`agentkit/tracing/tracer.py`, ADR 0008). One drive of a run — start,
resume after a decision, retry — is one trace; all traces of a run share `session.id = run_id`.

```
run | run.resume | run.retry                         (AGENT, root; tags: kind, profile:<p>, mode:<m>)
├── node:<name>                                       (AGENT; cost_usd; WARNING level when the node stops the run)
│   ├── tool:<server>.<tool>                          (TOOL, API process; W3C traceparent sent in MCP _meta)
│   │   └── mcp:<server>.<tool>                       (TOOL, MCP server process — same trace)
│   └── llm:<task>                                    (GENERATION: model, usage incl. cache, cost, prompt name/version)
└── …
```

Logs are JSON lines with `run_id`, `node` and the active `trace_id`; `llm_called` events and
`GET /runs/{id}` carry `trace_id` and `trace_url`.

Node spans also carry `context.evidence.*` (what the context budget kept and dropped, ADR 0011) and, when a
guardrail acted, a `guardrail` span event per action plus the `guardrails` attribute (kinds and actions). The same
actions reach the run timeline as `guardrail_triggered` SSE events and stay in `state.guardrail_events`; they hold
rule names, counts and masked values — never the raw contact data or the full offer text (`specs/005`).

## Backends

| `TRACING_EXPORTER` | Where spans go | Trace links |
|---|---|---|
| `none` (default without config) | nowhere (no-op tracer) | — |
| `console` | stderr (stdout belongs to MCP stdio) | — |
| `otlp` | `OTEL_EXPORTER_OTLP_(TRACES_)ENDPOINT` (+ `OTEL_EXPORTER_OTLP_HEADERS`) | `TRACE_URL_TEMPLATE` |
| `langfuse` | `<LANGFUSE_BASE_URL>/api/public/otel` (Basic auth with the project keys) | needs `LANGFUSE_PROJECT_ID` |

Left empty, `TRACING_EXPORTER` becomes `langfuse` when both Langfuse keys are set, `otlp` when an OTLP endpoint
is set. The MCP servers read the same variables (stdio children inherit the API's environment; in compose
every service gets `.env`).

### Langfuse, self-hosted (local)

```bash
docker compose -f deploy/observability/langfuse.compose.yml up -d    # ~2 GB of images, UI on http://localhost:3000
# .env
TRACING_EXPORTER=langfuse
LANGFUSE_BASE_URL=http://localhost:3000        # from containers: http://host.docker.internal:3000
LANGFUSE_PUBLIC_KEY=pk-lf-local
LANGFUSE_SECRET_KEY=sk-lf-local
LANGFUSE_PROJECT_ID=offer-copilot
```

Login `admin@offer-copilot.local` / `offer-copilot-local` (fixed local values — do not expose this stack).
Langfuse v4 runs in "events_only" mode: read data back with `GET /api/public/v2/observations?traceId=…` and
`GET /api/public/v3/scores`.

### Langfuse Cloud

Set the project's keys and `LANGFUSE_BASE_URL` (EU `https://cloud.langfuse.com`, US `https://us.cloud.langfuse.com`)
and the project id from the project URL.

### Jaeger (any OTLP backend)

```bash
docker compose --profile observability up -d jaeger                  # UI http://localhost:16686
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318                    # inside compose: http://jaeger:4318
TRACE_URL_TEMPLATE=http://localhost:16686/trace/{trace_id}
```

## Feedback scores

With the Langfuse exporter, each human decision becomes scores on the trace that produced the draft:
`human_decision` (categorical: approve / reject / revise) and, for approve/reject, `approved` (boolean, comment
"approved with edits" when the user edited the draft). Scores are best-effort: a Langfuse outage never blocks
a run (`agentkit/tracing/langfuse.py`).

## Verified

- `tests/unit/test_tracing.py` (in-memory exporter): hierarchy, attributes, propagation through MCP `_meta`,
  log correlation, score payloads.
- `tests/integration/test_api_e2e.py::test_run_is_one_trace_per_drive`: a full API run on the fake LLM.
- Manually against Langfuse 4.94 (self-hosted compose above): a full API run → 26 observations in one trace,
  including `mcp:profile-kb.*` spans from the MCP subprocesses, generations with model/usage/cost/prompt, and the
  decision scores. Against Jaeger 2.11: spans arrive over OTLP/HTTP.

## Not yet

- FastAPI / psycopg auto-instrumentation (HTTP and SQL spans) — add `opentelemetry-instrumentation-*` when
  needed; the run/node/tool/LLM layer is what matters for debugging agents.
- Prompt and dataset sync to Langfuse (prompts live in `prompts/`; evals in `evals/`).
