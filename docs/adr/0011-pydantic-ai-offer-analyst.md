---
status: accepted
date: 2026-12-08
---

# 0011 — Pydantic AI for offer extraction

## Context and problem statement
Spec §5.4 asks for the offer analyst to be a Pydantic AI agent embedded in the LangGraph graph, using the same model router and MCP tools.

## Decision drivers
- show framework interoperability
- typed output with validation and retries
- same model config, fallbacks and cost accounting

## Considered options
1. Keep LangChain structured output
2. Pydantic AI agent with an output validator, models from the same factory

## Decision outcome
Chosen: **Pydantic AI agent**. The node fetches/parses the offer through MCP (deterministic, ADR 0001) and runs a Pydantic AI agent whose output validator raises `ModelRetry` when extracted skills do not appear in the offer text. Models come from `get_pydantic_ai_model(task)`; usage is converted to `UsageRecord`; the fake provider maps to `FunctionModel`.

### Consequences
- Bad / trade-off: A second model stack in the codebase (contained in the registry).

## Links
- docs/spec.md §5.4 · `app/graph/nodes/offer_analyst.py`
