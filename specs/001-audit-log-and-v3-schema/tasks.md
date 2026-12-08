# 001 — Audit log and v3 schema: tasks

One task at a time: test first, then code, then tick the box and commit.

- [x] **T1** — migration `004_v3.sql` · covers AC1, AC2 · test: `tests/integration/test_audit.py::test_v3_schema`, `::test_audit_log_is_append_only`
- [x] **T2** — `app/audit.py` (entry validation, record, query) · covers AC3, AC7 · test: `tests/unit/test_audit_entry.py`, `tests/integration/test_audit.py::test_record_and_query`
- [x] **T3** — tracker writes audit rows in the same transaction; MCP tools take `actor` · covers AC3 · test: `tests/integration/test_tracker.py::test_tracker_changes_are_audited`
- [x] **T4** — RunManager audits create / decision / retry; API passes `actor="user"` to the tracker; `GET /audit` · covers AC4, AC5, AC7 · test: `tests/integration/test_api_e2e.py` (audit assertions)
- [x] **T5** — `app/retention.py` (`delete_run`, `sweep_runs`) · covers AC6 · test: `tests/integration/test_audit.py::test_delete_run_keeps_audit`
- [x] **T6** — docs: CHANGELOG entry, spec stage table

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q
```
