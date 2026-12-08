---
status: accepted
date: 2026-12-08
---

# 0008 — Vendor-neutral tracing: `Tracer` interface, Langfuse and OTLP exporters

## Context and problem statement
Spec §10 asks for traces of every run with nested node, tool and LLM spans, tokens, cost, prompt versions; Langfuse is the primary backend, LangSmith/OTLP alternatives.

## Decision drivers
- one trace end to end (API → graph → MCP servers)
- no hard dependency on one vendor
- testable without a backend

## Considered options
1. LangChain callback handlers per vendor
2. OpenTelemetry spans with GenAI attributes, exported to Langfuse (OTel-native SDK) or any OTLP endpoint

## Decision outcome
Chosen: **OpenTelemetry under a small `Tracer` interface**. `agentkit.tracing` creates run → node → tool/generation spans. `TRACING=langfuse|otlp|none`. The W3C `traceparent` travels to MCP servers in the request `_meta`, so server spans join the same trace. Tests use an in-memory exporter.

### Consequences
- Bad / trade-off: Langfuse-specific features (prompt linking, scores) go through its SDK in one adapter module.

## Links
- docs/spec.md §10 · `agentkit/tracing/`
