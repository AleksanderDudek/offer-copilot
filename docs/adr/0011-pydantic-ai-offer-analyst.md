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
Chosen: **Pydantic AI agent on the task model layer**. The node fetches/parses the offer through MCP (deterministic, ADR 0001) and runs `offer_agent`, a `TaskAgent("offer_extraction", OfferSpec)` (`agentkit/llm/agents.py`). Its output validator raises `ModelRetry` when extracted skills do not appear in the offer text (compared without spaces/punctuation) or the title is empty; on the last allowed attempt it drops the ungrounded skills instead of failing. `TaskAgent` walks the task's candidates like `get_structured`: models come from `build_pydantic_ai_model` in the registry (Anthropic, OpenAI-protocol, Ollama; the fake provider maps to `FunctionModel`), settings follow the catalog capabilities (no `temperature` for Claude 5.5, `anthropic_effort`), output is requested natively (JSON schema) when the model has `structured_output`, through an output tool or the prompt otherwise, and usage becomes `UsageRecord`s from Pydantic AI's `RunUsage`. A model that exhausts its output retries counts as failed and the next candidate answers. `get_pydantic_ai_model(task)` returns the primary wrapped in a `FallbackModel` for code that wants a plain Pydantic AI model.

Verified against pydantic-ai-slim 2.79 (installed source): a run-level `output_type` cannot be combined with output validators, hence one underlying `Agent` per output mode inside `TaskAgent`.

### Consequences
- Good: typed output with self-correction; the same fallbacks, budget and cost accounting as the rest of the graph.
- Bad / trade-off: A second model stack in the codebase (contained in the registry and `agentkit/llm/agents.py`).

## Links
- docs/spec.md §5.4 · `app/graph/nodes/offer_analyst.py` · `agentkit/llm/agents.py` · `specs/004-context-and-pydantic-ai`
