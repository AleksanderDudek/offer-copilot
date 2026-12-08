# 008 — quick check, estimates, metrics: tasks

- [x] **T1** — `mode` on runs, `triage` node + routing, triage/approval pauses in the run manager, `draft`/`stop`
  actions, `stopped` status, audit; ADR 0012 status wording · AC1, AC2, AC3
  (tests: `tests/unit/test_graph.py` quick-mode tests, `tests/integration/test_api_metrics.py::test_quick_check_*`)
- [x] **T2** — `config/cost_model.yaml` + `app/services/estimates.py` + `POST /runs/estimate` · AC4, AC7
  (tests: `tests/integration/test_api_metrics.py::test_estimate_*`, `tests/unit/test_slo.py`)
- [x] **T3** — `config/slo.yaml`, `config/alerts.yaml`, `app/slo.py`, `app/services/metrics.py`,
  `GET /metrics/summary`, node latency budget warning · AC5, AC6, AC7
  (tests: `tests/unit/test_slo.py` incl. start-up refusal and the latency warning,
  `tests/integration/test_api_metrics.py::test_metrics_summary`)
- [x] **T4** — README API table, CHANGELOG, spec table, plan (no new settings)

## Verification
```bash
uv run pytest -q tests/unit/test_graph.py tests/unit/test_slo.py tests/integration/test_api_metrics.py
uv run python evals/run_evals.py --profile cheap   # graph change: eval gate
```
