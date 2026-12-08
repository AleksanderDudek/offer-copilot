---
status: accepted
date: 2026-12-08
---

# 0002 — One provider-agnostic model router; every LLM call names a task

## Context and problem statement
The system must switch provider and model per task (cost/quality per step, offline mode, enterprise Azure), and evaluations must compare models per task. Hard-coded model clients scattered across nodes make that impossible.

## Decision drivers
- per-task model choice in config, not code
- capability validation at startup
- fallbacks across providers
- cost per task/model

## Considered options
1. Clients created in each node
2. A router keyed by task (`config/models.yaml`)
3. A hosted gateway (LiteLLM proxy, OpenRouter only)

## Decision outcome
Chosen: **A router keyed by task**. `agentkit.llm` builds clients only in `registry.py` (LangChain `init_chat_model`, and Pydantic AI models through `get_pydantic_ai_model`); provider quirks live only in `provider_features.py`. Layering: tasks → profile → `MODEL__<TASK>` → request overrides. Capabilities gate parameters (Claude 5.5 rejects `temperature`).

### Consequences
- Bad / trade-off: Two client stacks to keep in step (LangChain and Pydantic AI); mitigated by one candidate list and one usage/cost path.

## Links
- docs/spec.md §6 · `agentkit/llm/`
