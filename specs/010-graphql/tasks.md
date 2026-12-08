# 010 — GraphQL: tasks

- [x] **T1** — `check_access` refactor + WebSocket same-origin in local mode · AC5
  (tests: `tests/unit/test_api_auth.py`)
- [x] **T2** — `app/graphql/` types, loaders, schema (queries, mutations, subscription), router + context, mount,
  limits and error mapping · AC1–AC6 (tests: `tests/integration/test_graphql.py`)
- [x] **T3** — README (GraphQL section), ADR 0010 links, `.env.example` (`GRAPHQL_INTROSPECTION`), CHANGELOG,
  spec table, plan

## Verification
```bash
uv run pytest -q tests/unit/test_api_auth.py tests/integration/test_graphql.py
```
