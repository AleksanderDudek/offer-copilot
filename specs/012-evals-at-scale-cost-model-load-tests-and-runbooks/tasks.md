# 012 — Evals at scale, cost model, load tests and runbooks: tasks

One task at a time: test first, then code, then tick the box and commit.

- [x] **T1** — eight synthetic golden cases + `--private` loading, private results never a baseline · AC1, AC2 ·
  test: `tests/unit/test_golden_set.py` (loads, unique ids, statuses well-formed, private only on the flag, gate
  refuses a private baseline)
- [ ] **T2** — `scripts/cost_model.py` + `docs/cost-model.md` (generated tables from the latest golden run) · AC3,
  AC4 · test: `tests/unit/test_cost_model.py` (exact sums, profiles, cache share, self-hosted break-even, priors
  fallback, `--write` keeps the hand-written part)
- [ ] **T3** — fake provider `latency_s` (async-safe) · AC5 · test: `tests/unit/test_fake_latency.py`
- [ ] **T4** — `e2e_server.py --load`, `loadtest/` k6 scenarios and `run.sh`; run them, write
  `docs/reports/load-test.md`, fix the first bottleneck · AC6, AC7 · test:
  `tests/integration/test_load_server.py` (key required, limits raised, no web build needed)
- [ ] **T5** — runbooks + drift test · AC8 · test: `tests/unit/test_runbooks.py`
- [ ] **T6** — nightly workflow + test; re-run the keyless evals and the golden set (local profile, twice) and
  refresh `evals/report.md` · AC9 · test: `tests/unit/test_workflows.py`
- [ ] **T7** — docs: CHANGELOG (stage 13), README (evals, cost, load, runbooks), docs/spec.md table, DECISIONS,
  plan P10 ticked

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q
loadtest/run.sh runs 5 30s     # against scripts/e2e_server.py --load
```
