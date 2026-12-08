# 011 — Next.js frontend: tasks

- [x] **T1** — `web/` scaffold (Next.js, TS strict, lint, Vitest), `scripts/export_openapi.py`, generated client,
  `lib/api.ts`, `lib/sse.ts`, `lib/run.ts` · AC3, AC8, AC10 (tests: `web/src/lib/*.test.ts`)
- [x] **T2** — serving the export from FastAPI (`WEB_DIR`, fallback to the bundled UI) · AC10
  (tests: `tests/unit/test_web_serving.py`)
- [x] **T3** — pages: home (health hints, form, estimate), run (timeline, match, live draft, editor, triage,
  decisions, result, print), history, tracker, profile, dashboard, key dialog · AC1–AC9
- [x] **T4** — `scripts/e2e_server.py`, Playwright tests (critical path, quick check, axe) · AC5, AC9, AC10
  (tests: `web/e2e/*.spec.ts`)
- [x] **T5** — Dockerfile build stage, CI job (lint, typecheck, unit, build, API types check, e2e), README,
  CHANGELOG, ADR 0009 links, spec table, plan

## Verification
```bash
cd web && pnpm lint && pnpm typecheck && pnpm test && pnpm check:api && pnpm build && pnpm test:e2e
uv run pytest -q tests/unit/test_web_serving.py
```
