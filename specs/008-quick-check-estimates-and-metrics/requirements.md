# 008 — quick check, estimates, metrics: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §5.2 (triage), §9.1, §9.4, §10, §10.1  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
Every run pays for the whole pipeline (analysis, matching, writing, review) even when the candidate only wants to
know whether an offer is worth applying to — reviewing ten offers costs ten full applications. Before starting
a run nobody can tell what it will cost or how long it will take with the chosen model profile. Cost, latency,
fallbacks and guardrail hits are recorded per run, but nothing summarises them or says when they drift past a
target.

## User stories
- As a candidate going through many offers, I want a quick check (analysis + match, about a third of the cost)
  and then decide per offer: write the application (same run, nothing analysed twice) or skip it.
- As a candidate, I want to see the expected cost and time of a run for a model profile before I start it.
- As an operator, I want one summary of cost and latency per task and model, SLO status, firing alerts and the
  latest evaluation results.

## Acceptance criteria
- **AC1** — Given `POST /runs {mode: "quick"}`, when matching finishes, then the run pauses with status
  `awaiting_triage` and an `awaiting_triage` event carrying the match summary (score, counts, strengths, gaps,
  missing requirements); no writing or review model is called.
- **AC2** — Given a run awaiting triage, when `POST /runs/{id}/resume {action: "draft"}` is sent, then the same run
  continues to the writer (offer and match are not computed again) and ends at `awaiting_approval` like a full
  run; `{action: "stop"}` ends it with status `stopped`. Approval actions on a triage pause (and triage actions on
  an approval pause) → 409 naming the allowed actions. Each decision is audited.
- **AC3** — Given `mode` is omitted, then the run is a full run exactly as before (no triage pause).
- **AC4** — Given `POST /runs/estimate {mode, model_profile?, model_overrides?}`, then the answer gives the expected
  cost (low / expected / high, USD) and duration per task with the model each task would use, based on the median
  of recent finished runs when there are any (`source: history`) and on `config/cost_model.yaml` otherwise
  (`source: prior`); a profile or override that is invalid → 422 like `POST /runs`; an expected `high` above
  `MAX_COST_PER_RUN_USD` is flagged.
- **AC5** — Given `GET /metrics/summary?days=N`, then the answer has, for the window: runs by status, cost per run
  (p50 / p95 / total), time to the first decision point (p50 / p95), per task × model calls, cost, latency p50 / p95
  and fallback rate, node latency p95, reviewer failure rate, guardrail hits per run, the SLO targets from
  `config/slo.yaml` with `met: true|false|null` (null = no data), the alerts from `config/alerts.yaml` that fire,
  and the latest result of each evaluation kind in `evals/results/`.
- **AC6** — Given a node finishes slower than its latency budget in `config/slo.yaml`, then a warning is logged
  with the node, duration and budget (and the summary's node p95 shows it).
- **AC7** — `config/slo.yaml`, `config/alerts.yaml` and `config/cost_model.yaml` are validated at start-up; an
  invalid file stops the app with a message naming the file and field.

## Out of scope
- Live draft streaming, MCP result caching, parallel matching batches (spec 009); GraphQL (spec 010).
- Sending alerts anywhere (Slack, e-mail): the summary lists them; Prometheus/Grafana rules come with Helm.
- A UI for any of this (the Next.js frontend, stage 12).

## Constitution check
- [x] LLM calls only through `agentkit.llm` — no new LLM calls; triage is a human decision point
- [x] Data and network access only through MCP tools — triage reads only the graph state
- [x] Provenance — the triage summary is the match report (cited evidence unchanged)
- [x] Untrusted input isolated — unchanged
- [x] Testable without API keys — fake provider; estimates and metrics from recorded events
- [x] Every human decision audited — `run.decision` with `draft` / `stop`
