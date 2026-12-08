# 002 — Tracing: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §10, §10.1 (distributed tracing), §16 stage 4  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
Debugging a slow or wrong run means reading SSE events and JSON logs from three processes. There is no single
view of a run with its nodes, MCP calls (including what happened inside the MCP server) and LLM calls with
tokens, cost and prompt versions, and human feedback is not connected to what produced the draft.

## User stories
- As a developer, I want one trace per run in Langfuse (or any OTLP backend), so that I can see where time and
  money went and which prompt version produced an answer.
- As an operator, I want the API, logs and UI to link to the trace, so that I can jump from a run to its trace.
- As the maintainer, I want human approve/reject decisions recorded as scores, so that I can tune prompts on real feedback.

## Acceptance criteria
- **AC1** — Given tracing is enabled, when a run executes, then there is one trace with root `run`, a child per
  node, tool spans under nodes and generation spans (model, usage, cost, prompt name/version) under nodes;
  every span carries the session id (= run id) and tags.
- **AC2** — Given a tool call through the gateway, when the MCP server handles it, then the server's span is a
  child of the gateway's span in the same trace (W3C `traceparent` in the request `_meta`).
- **AC3** — Given `TRACING_EXPORTER` / Langfuse / OTLP env, when the app starts, then spans go to that backend;
  with nothing configured tracing is a no-op.
- **AC4** — Given a traced run, when `GET /runs/{id}` is called or an `llm_called` event is emitted, then
  `trace_id` and (when a UI is known) `trace_url` are included; log lines carry `trace_id`.
- **AC5** — Given the Langfuse exporter, when the user decides on a draft, then `human_decision` (and
  `approved` for approve/reject) scores are attached to the trace that produced the draft; failures never block the run.
- **AC6** — Given a resume or retry, when it runs, then it is a new trace in the same session.

## Out of scope
- HTTP/SQL auto-instrumentation; prompt and dataset sync to Langfuse; LangSmith exporter (same OTLP path).

## Constitution check
- [x] LLM calls only through `agentkit.llm` — generation spans are recorded from the usage record
- [x] Data and network access only through MCP tools — unchanged; context travels in `_meta`
- [x] Provenance — n/a
- [x] Untrusted input isolated — spans carry no prompt/offer text (only names, ids, numbers)
- [x] Testable without API keys — in-memory exporter
