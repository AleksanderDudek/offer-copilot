# 012 — Evals at scale, cost model, load tests and runbooks: requirements

**Status:** accepted  ·  **Spec section:** docs/spec.md §6.4, §10.1, §11, stage 13  ·  **Owner:** Offer Copilot

## Problem
The golden set has six offers, so one noisy case moves an aggregate by 15 points and the requirement themes of the
offers the project targets (evals, cost, legacy integration, GraphQL, Azure, SDLC) are barely covered. Nobody can
answer "what does this cost at 1 000 runs a month, on which profile, and when does our own GPU pay off?", nobody
knows where the API gives way under parallel runs, and when a run is slow or fails there is no written path from
the symptom to the cause.

## User stories
- As the maintainer, I want a golden set that covers every requirement theme of the target offers, so that a prompt
  or model change is judged on more than six cases.
- As someone pricing the system for a client, I want the cost per run and per 1 000 runs for each model profile,
  with and without prompt caching and against a self-hosted model, computed from measured usage.
- As an operator, I want to know how many parallel runs the API sustains before the SLOs break, and what breaks
  first.
- As the person on call, I want runbooks that take me from a symptom (slow run, provider errors, MCP errors, a
  backlog of runs) to its cause in the dashboard, logs and traces.

## Acceptance criteria
Each criterion maps to at least one test (named in `tasks.md`). None needs an API key.

- **AC1 (golden set)** — Given `evals/golden/`, then it holds at least 14 cases: the six existing ones plus eight
  synthetic offers written in the style of the offers named in docs/spec.md §11 (fictional companies, the same
  requirement themes), each with expected required and nice-to-have skills and an expected status for every
  scored skill against the demo profile; every case loads, ids are unique, every status key is a scored skill and
  every status is `direct`, `transferable` or `missing`.
- **AC2 (private cases)** — Given cases in `evals/golden/private/` (git-ignored), when `run_evals.py --private`
  runs, then they are evaluated with the public ones, and results from a run with private cases are marked as such
  and never become the gate's baseline; without the flag they are not loaded.
- **AC3 (cost model)** — Given measured usage (the latest full golden result, or `llm_called` events in the
  database) and `config/models.yaml`, when `scripts/cost_model.py` runs, then for the default profile and every
  profile in `models.yaml` it reports the cost per run and per 1 000 runs, by task, at catalogue prices; with
  `--cache-share s` the input tokens of tasks on models with `prompt_caching` are priced at the cache-read price for
  share `s`; with GPU price, throughput and utilisation it reports a self-hosted cost per run and the monthly
  volume at which a self-hosted model costs less than each API profile. Without measured usage it falls back to the
  priors in `config/cost_model.yaml` and says so. The numbers are exact sums of tokens × prices (unit-tested).
- **AC4 (cost document)** — Given the script's markdown output, then `docs/cost-model.md` explains the method and
  assumptions and holds the generated tables between markers; `scripts/cost_model.py --write` replaces only the
  generated part.
- **AC5 (simulated latency)** — Given the fake provider with `latency_s` set, when several calls run concurrently
  from async code, then each takes at least `latency_s` and they overlap (the event loop is not blocked), for
  plain, streamed, structured and Pydantic AI calls.
- **AC6 (load server)** — Given `scripts/e2e_server.py --load`, then it serves the API without the web build, with
  fake models answering after a configurable latency, behind an API key and with rate limits high enough not to be
  the thing measured.
- **AC7 (load tests)** — Given the k6 scenarios in `loadtest/` (parallel runs to approval and resume, GraphQL
  queries, SSE replays), when they run against the load server, then each has thresholds (errors < 1 %, p95 of
  every request type) and the report `docs/reports/load-test.md` records the measured numbers per load level, the
  first bottleneck, what was changed because of it and the SLO outcome from `GET /metrics/summary`.
- **AC8 (runbooks)** — Given `docs/runbooks/`, then there is a runbook for a slow run, provider timeouts and
  errors, MCP errors, and a backlog of runs, each with symptoms, where to look, the commands to run and the fixes;
  every log message, event type, alert name, metric and config key a runbook names exists in the code or config
  (a unit test checks this, so the runbooks cannot drift).
- **AC9 (nightly)** — Given `.github/workflows/evals.yml`, then it also runs nightly: the keyless evals (retrieval
  ablation, injection set in heuristics mode, chunking experiment) always; the golden set on the `cheap` profile
  only when the provider key is configured, otherwise a visible warning; a short k6 smoke against the load server;
  results uploaded as artifacts. A unit test checks the schedule and the guard on the keyed step.

## Out of scope
- Langfuse Datasets sync of the golden set (§10) — later, with the Langfuse prompt sync.
- `framework_compare.py` (stretch, §18).
- Load tests against real providers (cost; the fake provider's latency stands in for them).
- Autoscaling decisions (stage 15, Kubernetes).

## Constitution check
- [x] LLM calls only through `agentkit.llm` with a named task — no new task; the fake provider gains a latency knob
- [x] Data and network access only through MCP tools — unchanged (load tests drive the public API)
- [x] Provenance (`chunk_id`) for every fact the feature produces — unchanged; the golden set measures grounding
- [x] Untrusted input isolated; no write tools for writer/reviewer — unchanged; synthetic offers go through the
  same `<untrusted_offer>` path
- [x] Testable without API keys (fake provider)
