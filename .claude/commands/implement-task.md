---
description: Implement one task from a feature spec (specs/NNN-*/tasks.md), test-first, then tick it off
argument-hint: <spec folder or number> <task number>
---
Implement task **T$2** from the specification `specs/$1*/`.

1. Read `docs/constitution.md`, then `requirements.md`, `design.md` and `tasks.md` of that spec. If the task
   does not exist or the spec is not accepted, stop and say so.
2. Write the test named in the task first and run it - it must fail for the right reason.
3. Implement the smallest change that makes it pass; keep to the design (or update `design.md` and say why).
4. Run `uv run ruff check . && uv run ruff format --check . && uv run mypy agentkit app kg retrieval mcp_servers`
   and the relevant tests; then the whole `uv run pytest -q`.
5. Tick the task in `tasks.md`, mention the AC it covers, and propose a commit message (do not push).
