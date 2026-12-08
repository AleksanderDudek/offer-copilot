---
status: accepted
date: 2026-12-08
---

# 0005 — `agentkit` is a standalone, reusable package

## Context and problem statement
The model router, MCP gateway, tracing, context engineering, prompt library and eval toolkit are useful beyond this app (spec §15: reference implementation / accelerator). Imports of `app.*` inside them would make reuse impossible.

## Decision drivers
- reuse in other projects
- clear layering
- testable without the app

## Considered options
1. Keep everything under `app/`
2. Separate package in the same repo with no upward imports
3. Separate repository now

## Decision outcome
Chosen: **separate package in the same repo**. `agentkit/` imports no application package (a unit test parses its imports). It is configured from the environment or by a host-registered settings provider (`agentkit.settings.set_settings_provider`); the app registers its task list with `declare_tasks`.

### Consequences
- Bad / trade-off: Small indirection for settings; one more top-level package.

## Links
- `agentkit/settings.py`, `tests/unit/test_prompts.py::test_agentkit_does_not_import_the_application`
