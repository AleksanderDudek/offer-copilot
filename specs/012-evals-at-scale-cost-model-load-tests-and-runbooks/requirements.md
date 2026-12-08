# 012 — Evals at scale, cost model, load tests and runbooks: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §6.4, §10.1, §11, stage 13  ·  **Owner:** Offer Copilot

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
  every status is `direct`, `transferable` or `missing`. Each case names the offer it imitates (`style_of`), and each
  of the nine offers named in §11 has exactly one case. The full-set baseline (`evals/baseline/golden.json`)
  requires all 14 cases; a PR runs a named three-case smoke subset on the `cheap` profile against its own baseline
  (`evals/baseline/golden-smoke.json`).
- **AC2 (private cases)** — Given cases in `evals/golden/private/` (git-ignored, labelled against the user's real
  profile), when `run_evals.py --private` runs, then only the private cases run (never mixed with the public ones,
  which are labelled against the demo profile), the result is saved under `evals/results/private/` (git-ignored),
  marked private, and kept out of `evals/report.md`, the dashboard's eval list and the gate; without the flag they
  are not loaded.
- **AC3 (cost model)** — Given measured usage (the latest full, non-private golden result, preferring one not on
  the `local` profile; or `llm_called` events of finished runs in the database) and `config/models.yaml`, when
  `scripts/cost_model.py` runs, then for the default profile and every profile in `models.yaml` it reports the cost
  per run and per 1 000 runs, by task, at catalogue prices. Usage of the eval-only `judge` task is left out. With
  `--cache-share s` the input tokens of tasks on models with `prompt_caching` are priced at the cache-read price for
  share `s`; from the database the measured cache tokens are used as they are. With GPU price, throughput and
  utilisation it reports a self-hosted cost per run, the number of GPUs a monthly volume needs, and, for each API
  profile that costs more than $0 a run, the monthly volume above which the self-hosted model is cheaper. Without
  measured usage it falls back to the priors in `config/cost_model.yaml` and says so. The report names its source.
  The numbers are exact sums of tokens × prices (unit-tested).
- **AC4 (cost document)** — Given the script's markdown output, then `docs/cost-model.md` explains the method and
  assumptions and holds the generated tables between markers; `scripts/cost_model.py --write` replaces only the
  generated part.
- **AC5 (simulated latency)** — Given the fake provider with `latency_s` set, when several calls run concurrently
  from async code, then each takes at least `latency_s` and they overlap (the event loop is not blocked): 64
  concurrent calls at 0.2 s finish in under 1 s, for plain, streamed, structured and Pydantic AI calls.
- **AC6 (load server)** — Given `scripts/e2e_server.py --load`, then it serves the API without the web build, with
  fake models answering after a configurable latency, behind an API key read from the environment, with
  `rate_limit_reads_per_minute` and `rate_limit_writes_per_minute` high enough not to be the thing measured, the
  fake provider capped at the same `max_concurrency` (8) as the real cloud providers, and a fake model whose call
  log does not grow without bound.
- **AC7 (load tests)** — Given the k6 scenarios in `loadtest/` (parallel runs to approval and resume, GraphQL
  queries, SSE replays), when they run against the load server, then each declares thresholds: failed requests
  < 1 % and checks passing > 99 % (a GraphQL error comes back with HTTP 200), p95 of `POST /runs` < 500 ms, of `POST /runs/{id}/resume` < 500 ms, of a GraphQL query < 500 ms, of an SSE
  replay of a finished run < 1 s, and of a whole run to its approval (the SSE response, measured to its end) under
  the latency budget the scenario states; a unit test checks the scripts declare them. The report
  `docs/reports/load-test.md` records the measured numbers per load level, the first bottleneck, what was changed
  because of it (a fix bigger than a day of work is recorded as a finding with a proposed fix instead) and the SLO
  outcome from `GET /metrics/summary`.
- **AC8 (runbooks)** — Given `docs/runbooks/`, then there is a runbook for a slow run, provider timeouts and
  errors, MCP errors, and a backlog of runs, each with symptoms, where to look, the commands to run and the fixes;
  every log message, event type, alert name, metric and config key a runbook names exists in the code or config
  (a unit test checks this, so the runbooks cannot drift).
- **AC9 (nightly)** — Given `.github/workflows/evals.yml`, then it also runs nightly: the keyless evals (retrieval
  ablation, injection set in heuristics mode, chunking experiment) always; the full golden set on the `cheap`
  profile (graph from the rules extractor, spend capped at $3 when no input sets it) only when the provider key is
  configured, otherwise a visible warning; a short k6 smoke against the load server; results uploaded as artifacts
  (never private ones). The nightly golden run is a report, not a gate (its baseline is the PR smoke's job). A unit
  test checks the schedule, the guard on the keyed step and the default spend cap.

## Out of scope
- Cost and latency thresholds in the gate (§11 "koszt / latencja: raport + progi"): the cost model and the load
  report give the numbers; bounds are added with `gate.py --update` once a full golden run on a cloud profile
  exists to set them from.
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
- [x] Secrets and private data — the load server's key comes from `LOAD_API_KEY` and reaches k6 through the
  environment, never a script, a report or a log; private golden cases and their results are git-ignored and never
  leave the machine (not uploaded by CI, not in the report)
