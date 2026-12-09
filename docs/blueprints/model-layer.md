# Blueprint: a provider-agnostic model layer

## Problem

Code that calls an LLM client directly ties every call site to one provider, one model name and that model's
parameter quirks. Moving a task to a cheaper model, a self-hosted one or the client's own cloud tenant becomes a
refactor; fallbacks, cost accounting and budgets get written again at each call, and unit tests need a key.

## Shape

- **Tasks, not models.** Every LLM call names a task (`matching`, `writing`, …). A task maps to a model, its
  fallbacks and its parameters in one configuration file; call sites never name a model.
- **A catalog with capabilities and prices.** Each model lists what it accepts (`temperature`, `effort`,
  structured output, tools) and what it costs. A parameter is sent only when the model has the capability.
- **Profiles over tasks.** A named profile (cheap, quality, local, a cloud tenant) overrides some tasks; an
  environment variable and a per-request override sit on top, in that order. An override means "exactly this
  model", with no silent fallback.
- **One place for provider code.** Client construction and provider-specific request shapes live in one module and
  one factory; the rest of the code base only sees the task helpers.
- **Every call is accounted.** The helper walks the fallbacks itself, checks a per-run budget before each call and
  records which model answered, its tokens, its cost and the prompt version.
- **A fake provider.** Unit tests script the model's answers through the same helpers, without a network or a key.

## In this repository

- Configuration: tasks in `config: config/models.yaml#tasks`, the catalog in `config: config/models.yaml#models`,
  profiles in `config: config/models.yaml#profiles`; validated at start-up by
  `code: agentkit/llm/capabilities.py::validate_models_config`.
- Helpers: `code: agentkit/llm/registry.py::get_model`, `code: agentkit/llm/structured.py::get_structured`,
  `code: agentkit/llm/structured.py::get_text`, `code: agentkit/llm/registry.py::get_pydantic_ai_model` and
  `code: agentkit/llm/agents.py::TaskAgent` for a Pydantic AI agent.
- Provider code: `code: agentkit/llm/provider_features.py::chat_model_kwargs` (parameters by capability) and
  `code: agentkit/llm/provider_features.py::is_refusal` (a refusal is a failure that falls back).
- Cost: `code: agentkit/llm/usage.py::RunBudget` and `code: agentkit/llm/usage.py::compute_cost`; prices meet the
  cost model in `doc: docs/cost-model.md`.
- Fake models: `code: agentkit/llm/fake.py::FakeChatModel`.
- Decisions: `doc: docs/adr/0002-model-router-per-task.md`, `doc: docs/adr/0011-pydantic-ai-offer-analyst.md`.

## Reuse

1. Copy `dir: agentkit/llm` with the rest of `dir: agentkit` (it does not import the application:
   `test: tests/unit/test_prompts.py::test_agentkit_does_not_import_the_application`).
2. Write your own `config/models.yaml`: the providers you use, the catalog entries with prices and capabilities,
   one task per kind of call, and a `local` profile so the system runs offline.
3. Add a call the way the `doc: .claude/skills/add-llm-task/SKILL.md` skill does: a task, a versioned prompt in
   `dir: prompts`, the helper call, a fake-model test and an evaluation case.
4. Choose a model per task by measurement, not by name:
   `cmd: uv run python evals/model_matrix.py --task matching --models anthropic:claude-haiku-5-5,anthropic:claude-sonnet-5-5`.

## Tests

- Fallback and billing: `test: tests/unit/test_llm_router.py::test_fallback_after_simulated_429`,
  `test: tests/unit/test_llm_router.py::test_refusal_falls_back_and_bills_the_refused_attempt`.
- Budget: `test: tests/unit/test_llm_router.py::test_budget_is_enforced`.
- Overrides: `test: tests/unit/test_llm_router.py::test_request_override_selects_model_exactly`,
  `test: tests/unit/test_llm_config.py::test_override_replaces_fallbacks`.
- Capabilities: `test: tests/unit/test_llm_config.py::test_claude_55_gets_effort_but_never_temperature`.
- Configuration: `test: tests/unit/test_llm_config.py::test_real_config_is_valid_for_every_profile`,
  `test: tests/unit/test_llm_config.py::test_local_profile_is_fully_offline`.
- No client outside the layer: `test: tests/unit/test_architecture.py::test_graph_nodes_reach_data_and_network_only_through_mcp`
  refuses a provider SDK imported by a graph node.

## Pitfalls

- **A parameter one model needs, another rejects** (DECISIONS 9): Claude 5.5 models answer `temperature` with HTTP
  400 and take `effort` instead. Make parameters capabilities of the catalog entry, not fields of the call.
- **Library fallbacks hide who answered** (DECISIONS 11): walk the fallbacks yourself, so the usage record names
  the model that answered, a refusal (HTTP 200) also falls back, and a discarded paid attempt is still billed.
- **An override that falls back is not an override** (DECISIONS 12): a model matrix would silently measure the
  fallback. An override replaces the task's fallbacks.
- **Budgets are checked before the call** (DECISIONS 13), and a run's cost is what the budget saw, not what the
  state collected (DECISIONS 35): a node that fails after paying returns no usage.
- **No usable model is a refusal, not a failure** (DECISIONS 33): a missing key for every candidate is a 422 with
  the fix spelled out, before any work starts.
