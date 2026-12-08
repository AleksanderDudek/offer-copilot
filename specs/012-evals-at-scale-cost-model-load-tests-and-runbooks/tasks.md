# 012 — Evals at scale, cost model, load tests and runbooks: tasks

One task at a time: test first, then code, then tick the box and commit.

- [x] **T1** — eight synthetic golden cases + `--private` loading, private results never a baseline · AC1, AC2 ·
  test: `tests/unit/test_golden_set.py` (loads, unique ids, statuses well-formed, private only on the flag, gate
  refuses a private baseline)
- [x] **T1b** — after the spec review: `--private` runs only the private cases and skips the report; `style_of` on
  every case; `golden.json` requires 14 cases; `golden-smoke.json` + the PR gate on the three-case cheap subset
  (`meta.only` sorted) · AC1, AC2 · test: `tests/unit/test_golden_set.py` (private alone, report untouched, every
  §11 offer once), `tests/unit/test_eval_gate.py` (smoke baseline matches a sorted subset run, not a full one),
  `tests/unit/test_workflows.py` (the PR gate runs and requires the smoke subset)
- [x] **T2** — `scripts/cost_model.py` + `docs/cost-model.md` (generated tables from the latest golden run) · AC3,
  AC4 · test: `tests/unit/test_cost_model.py` (exact sums, profiles, `judge` left out, a non-`local` result
  preferred, cache share, DB cache tokens as measured, GPU count, break-even only for paid profiles and "never",
  priors fallback named, `--write` keeps the hand-written part)
- [x] **T3** — fake provider `latency_s` (async-safe) and `max_calls` · AC5 · test: `tests/unit/test_fake_latency.py`
  (64 concurrent calls at 0.2 s under 1 s for plain, streamed, structured and Pydantic AI; the call log bounded)
- [x] **T4** — `e2e_server.py --load`, `loadtest/` k6 scenarios and `run.sh`; run them, write
  `docs/reports/load-test.md`, fix the first bottleneck (timebox: a day; bigger → a finding with a proposed fix) ·
  AC6, AC7 · test: `tests/integration/test_load_server.py` (key required, limits raised, provider cap 8, call log
  bounded, no web build needed), `tests/unit/test_loadtest_scripts.py` (every scenario declares the AC7
  thresholds; `run.sh` passes the key by environment only); the fix (MCP result validators compiled once per schema):
  `tests/unit/test_mcp_validation.py` (same outcome and message as the SDK in every case, one compile per schema)
- [x] **T5** — runbooks + drift test · AC8 · test: `tests/unit/test_runbooks.py`
- [x] **T6** — nightly workflow + test; re-run the keyless evals and the golden set (local profile, twice) and
  refresh `evals/report.md` · AC9 · test: `tests/unit/test_workflows.py` (schedule, keyed-step guard, spend cap
  default on a scheduled run, rules extractor, no private results in artifacts) · golden runs:
  `20261208T193054Z` (the second run on a loaded machine follows in its own commit)
- [ ] **T7** — docs: CHANGELOG (stage 13), README (evals, cost, load, runbooks), docs/spec.md table, DECISIONS,
  plan P10 ticked

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q
loadtest/run.sh runs 5 30s     # against scripts/e2e_server.py --load
```
