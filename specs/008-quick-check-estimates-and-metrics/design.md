# 008 — quick check, estimates, metrics: design

## Approach
- **Quick check (ADR 0012).** `RunRequest.mode: full | quick` (default `full`) is stored in `runs.mode` (column
  exists since migration 004) and in the graph state (`mode`). New node `triage`
  (`app/graph/nodes/triage.py`) between `profile_matcher` and `writer`: in quick mode it calls
  `interrupt({"type": "triage", ...})` with the match summary; in full mode the router skips it.
  `resume {action: draft}` → writer; `{action: stop}` → END with `decision: stop`. The run manager tells the two
  pauses apart by the interrupt payload's `type`: status `awaiting_triage` + event `awaiting_triage`, or
  `awaiting_approval` as today. `ResumeRequest.action` gains `draft | stop`; the manager checks that the action
  fits the pause (409 otherwise). A stopped run ends with status `stopped` and a `done` event
  `{approved: false, stopped: true}`. ADR 0012 said `screened`; the schema already uses `stopped`, ADR updated.
- **Estimates** (`app/services/estimates.py`). Tasks per mode and token priors per task come from
  `config/cost_model.yaml` (`modes.quick|full: [tasks]`, `tasks.<t>: {calls, input_tokens, output_tokens,
  latency_s}`). History: `llm_called` events of the last 50 finished runs of the same mode — per run and task the
  sum of calls and tokens; the median across runs is the expectation, p90 the high end, p10 the low end (priors:
  ×0.6 / ×1 / ×2). Latency per call: median `latency_ms` of that model in history, else the prior. Cost: tokens ×
  the catalog price of the model the task resolves to for the given profile/overrides (primary model; local
  models cost 0). Duration: sum over tasks of calls × latency (tasks run one after another).
- **Metrics** (`app/services/metrics.py`): SQL over `runs` and `run_events` in the window (`percentile_cont`):
  runs by status; cost per run; time from `runs.created_at` to the first `awaiting_triage|awaiting_approval|done|
  error` event; per task × model from `llm_called` data; node latency from `node_finished.ms`; reviewer failure
  rate from `node_finished` of `reviewer` (`summary.review.passed = false`); guardrail hits from
  `guardrail_triggered`; fallback rate = calls with `fallback_index > 0` / calls. Config models in
  `app/slo.py` (`SloConfig`, `AlertsConfig`) — SLO targets `{metric, op, target}` evaluated against the summary's
  values; alerts `{name, metric, op, threshold, severity, message}`. Latest eval results: newest
  `evals/results/*-<kind>.json` per kind, `aggregate` only (missing folder → empty).
- **Node latency budget**: `traced` looks up `slo.node_latency_ms[node]` and logs `node over latency budget`.
- **Config validation**: `load_slo_config()`, `load_alerts_config()`, `load_cost_model()` cached, called in the
  lifespan (like `assert_valid` for models) → `ConfigError`-style message with file and field.
- **Routes**: `POST /runs/estimate` (runs router, guarded), `GET /metrics/summary` (new `metrics` router, guarded).

## Alternatives considered
- Separate quick and full runs — rejected (ADR 0012): "write the application" would analyse the offer again.
- Prometheus metrics endpoint instead of a JSON summary — later with Helm (`/metrics` in Prometheus format can be
  added next to this without changing it); the summary serves the dashboard and needs no extra stack.
- Estimating from token counting of a dry-run prompt — rejected: needs the offer, costs time; history + priors
  are good enough for a pre-run hint and improve as runs accumulate.

## Risks
- Estimates from a handful of runs are noisy: the answer says how many runs it is based on.
- Metrics queries scan `run_events` for the window: fine at this scale (index on `run_id, seq`; a `ts` index is
  added if the load test shows it is needed).
