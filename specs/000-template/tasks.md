# NNN — <feature name>: tasks

One task at a time: test first, then code, then tick the box and commit.

- [ ] **T1** — <task> · covers AC1 · test: `tests/unit/test_<x>.py::test_<y>`
- [ ] **T2** — <task> · covers AC2 · test: `…`
- [ ] **T3** — docs: CHANGELOG entry, README/spec references, ADR if needed

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q
```
