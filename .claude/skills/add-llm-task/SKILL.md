---
name: add-llm-task
description: Add a new LLM call to Offer Copilot the right way - task in config/models.yaml, versioned prompt, router helper, fake-model tests and an eval case. Use whenever code needs a model.
---

# Add an LLM task

1. Name the task (snake_case, what it does: `guardrail_check`, not `haiku_call`).
2. `config/models.yaml` → `tasks.<name>`: model, `requires` (only what the code needs: `structured_output`,
   `tools`), `effort`/`temperature`, `max_tokens`, `timeout_s`, `context_budget_tokens`, fallbacks. Check that
   profiles (`cheap`, `quality`, `fast`, `local`) still make sense; add overlays if needed.
3. Add the task name to `APP_TASKS` in `app/config.py` and to `tests/fixtures/models.test.yaml`.
4. Prompt: `prompts/<name>/v1.md` with front matter (`name`, `version`, `task`, `author`, `model`,
   `changelog`) and add it to `config/prompts.yaml`. Untrusted content goes in `<untrusted_offer>` via
   `agentkit.context.wrap_untrusted`, never into the system prompt.
5. Call it only through `agentkit.llm`: `get_structured(task, Schema)`, `get_text(task)`,
   `get_tool_caller(task, tools)` or `get_pydantic_ai_model(task)`, passing `**llm_args(state)` in graph nodes.
   LLM-facing schemas avoid JSON-schema range keywords (clamp in validators instead).
   Outside a graph node (indexing, evaluations, scripts) open `app.guardrails.pii.pii_scope()` around the call,
   so personal data is pseudonymised for untrusted providers exactly as in a node (`traced` does it there).
6. Tests with the fake provider (`fakes` fixture): happy path, invalid output → repair, fallback.
7. Eval: add or extend a case in `evals/` and run the `run-evals` skill; record the result in the PR.
8. Model card: say when the task runs in `WHEN` in `scripts/model_card.py`, then
   `uv run python scripts/model_card.py --write` (`tests/unit/test_model_card.py` fails until the card shows the
   task).
