# Load test — parallel runs, GraphQL and SSE on one API process

**Date:** 2026-12-08 · **Scenarios:** `loadtest/` (k6 2.4.0) · **Server:** `scripts/e2e_server.py --load` ·
**Change made:** MCP tool results are validated with a compiled validator per schema (`agentkit/mcp/validation.py`,
DECISIONS 58) · **Open finding:** F1, one API process per database

## Question
How much parallel work does one API process carry, what gives out first, and do the SLOs in `config/slo.yaml` hold
under load?

## Setup
- **Machine:** Apple M3 Pro (11 cores, 36 GB). Postgres 16 + pgvector in Docker Desktop (11 CPUs, 16 GB). k6 also runs
  in Docker on the same machine, so the client competes with the server for CPU.
- **Server:** one uvicorn process with one worker. The API is the real application: API key auth, the LangGraph
  graph, the Postgres checkpointer and the three MCP servers (offers, profile KB, tracker) over stdio, using hash
  embeddings and the knowledge graph built by the rules extractor from the demo profile. The rate limits are raised
  out of the way (`LOAD_LIMIT`).
- **Models:** the fake provider answers every call after a fixed `--latency`. A run to approval makes 5 model calls
  (extraction, two matching batches, writing, review) and about 8 MCP tool calls. The provider is capped at
  `max_concurrency: 8`, like the cloud providers in `config/models.yaml`. One series lifts the cap to 64 to find the
  API's own limit (`--max-concurrency 64`).
- **Scenarios:**
  - `runs.js`: ramp up over 10 s, hold the load for 60 s, ramp down over 5 s. Each iteration does
    `POST /runs`, follows the run's SSE stream until it rests at approval ("run to approval"), approves it with
    `POST /runs/{id}/resume`, then sleeps 1 s.
  - `graphql.js`: the run list query and a single-run query against seeded runs.
  - `sse.js`: replays of finished runs' event streams.
- **Thresholds (spec 012 AC7):**
  - Under 1 % of requests fail, and over 99 % of checks pass. The checks see what an HTTP status does not: a
    GraphQL error comes back with a 200. (The checks threshold was added after these runs, on review; every check
    passed in every run, so no result changes.)
  - p95 under 500 ms for `POST /runs`, for resume and for each GraphQL query.
  - p95 under 1 s for an SSE replay.
  - p95 under `RUN_BUDGET_MS` for a run to approval: 30 s at 2 s a call, 5 s at 0.2 s a call.
- **Server metrics:** CPU from `ps` and `docker stats`, and Postgres connections from `pg_stat_activity` every 2 s.
  A cProfile of the server under 50 VUs located the hot spot.

## Results

All levels: 0 failed requests.

### A. Production-like: 2 s a model call, provider cap 8

| VUs | Runs/s | `POST /runs` p95 | resume p95 | run to approval, median | p95 |
|---|---|---|---|---|---|
| 2 | 0.16 | 15 ms | 7 ms | 10.1 s | 10.3 s |
| 5 | 0.40 | 13 ms | 9 ms | 10.1 s | 10.1 s |
| 10 | 0.70 | 13 ms | 7 ms | 11.4 s | 11.8 s |
| 20 | 0.75 | 17 ms | 9 ms | 23.6 s | 24.5 s |
| 40 | 0.78 | 23 ms | 7 ms | 45.5 s | **49.2 s** (budget 30 s) |
| 10, after the change | 0.69 | 14 ms | 7 ms | 11.4 s | 11.8 s |
| 40, after the change | 0.78 | 11 ms | 6 ms | 45.6 s | **49.1 s** |

Read scenarios:

| Scenario | VUs | Requests/s | p95 | Threshold |
|---|---|---|---|---|
| GraphQL run list | 20 | 105 iterations/s, both queries in each | 16 ms | 500 ms |
| GraphQL single run | 20 | (same iterations) | 135 ms | 500 ms |
| SSE replay of a finished run | 50 | 490 | 119 ms | 1 s |

These are the numbers after the change; before it they were 17 ms, 143 ms and 127 ms.

Throughput stops at 0.78 runs/s. That is the ceiling 8 slots allow: 8 ÷ (5 calls × 2 s) = 0.8 runs/s. Past about
8 runs in flight, extra runs queue for a model slot. Every run gets slower together: the matcher node's p95 is 20 s
for two 2 s calls. The API itself stays at single-digit milliseconds.

### B. Fast models: 0.2 s a call, provider cap 8

| VUs | Runs/s | `POST /runs` p95 | resume p95 | run to approval, median | p95 |
|---|---|---|---|---|---|
| 10 | 4.24 | 16 ms | 9 ms | 1.10 s | 1.15 s |
| 25 | 7.21 | 28 ms | 12 ms | 2.21 s | 2.31 s |
| 50 | 7.38 | 48 ms | 19 ms | 5.48 s | 5.66 s |
| 100 | 7.46 | 46 ms | 19 ms | 12.1 s | **12.4 s** (budget 5 s) |

The same wall appears at 8 runs/s: 8 ÷ (5 × 0.2 s). Each model call took 220 ms at p95 by its own measure, while
the matcher node took 4.9 s at p95 because of the wait for a slot. Postgres never had more than 5 active
connections out of 17.

### C. Provider cap lifted (64): the API's own limit, before and after the change

| VUs | Runs/s before | after | `POST /runs` p95 before | after | resume p95 before | after | run to approval p95 before | after |
|---|---|---|---|---|---|---|---|---|
| 10 | 4.12 | 4.31 | 121 ms | 18 ms | 16 ms | 9 ms | 1.27 s | 1.15 s |
| 25 | 8.03 | 10.42 | 438 ms | 21 ms | 317 ms | 12 ms | 2.79 s | 1.21 s |
| 50 | 11.66 | **15.61** | 233 ms | 129 ms | **524 ms** | 210 ms | 3.24 s | 2.17 s |
| 100 | 11.16 | 14.27 | **998 ms** | **626 ms** | **2041 ms** | **787 ms** | **7.12 s** | **6.28 s** |

Bold marks a crossed threshold.

## The first bottleneck, and what was changed
1. **Model slots (by design).** With the cloud providers' cap of 8, throughput is 8 ÷ (calls per run × seconds per
   call), whatever the API does. The cap protects the provider's rate limit, so it stays; the runbooks explain how
   to read and raise it (`docs/runbooks/slow-run.md`, `run-backlog.md`).
2. **One process's CPU.** Lifting the cap moved the wall to about 11 runs/s. There the API process used 97–99 % of
   one core. Postgres used 21–38 % of a core and the profile KB server up to 50 %. `POST /runs` and resume slowed
   down with the runs, because every request waits for the same event loop. A profile at 50 VUs found the cause:
   - Of 60.8 s of profiled CPU, 25.2 s went to `mcp`'s per-call result validation (2664 tool calls), and 23.3 s of
     that was `check_schema`.
   - mcp 1.30 checks the tool's output schema against the JSON Schema metaschema and compiles a new validator on
     every call. That costs 1–4 ms per call without the profiler, about 8 times a run.
3. **The change.** `agentkit/mcp/validation.py` compiles each tool's validator once per schema and keeps it for the
   session, as mcp 2.x does. Results are still validated, with the same checks and messages: a parity test compares
   it with the SDK on every outcome. Moving to mcp 2 instead was more than the one-day budget, because it renames
   result fields and needs a new `langchain-mcp-adapters`.
   - Throughput: 11.7 → 15.6 runs/s (+34 %).
   - The 50-VU level now passes every threshold (resume p95 524 → 210 ms).
   - `POST /runs` at 25 VUs: p95 438 → 21 ms.
   - The process still saturates one core at 100 VUs. That is the next limit (F1).

## SLO outcome (`GET /metrics/summary`, production-like pass after the change)
Source: 143 runs at 2 s a call. They are the 10- and 40-VU runs plus the runs seeded for the read scenarios.

| SLO | Target | Measured | Met |
|---|---|---|---|
| `time_to_first_event_p95_s` — first SSE event after `POST /runs` | ≤ 1 s | 0.016 s | yes |
| `time_to_decision_p95_s` — run start to the approval pause | ≤ 180 s | 49.1 s | yes |
| `cost_per_run_p95_usd` | ≤ $0.60 | $0.007 (fake prices) | yes |
| `run_error_rate` | ≤ 5 % | 0 % | yes |
| `llm_fallback_rate` | ≤ 10 % | 0 % | yes |

No alert fired and no node went over its latency budget. The k6 budget of 30 s for a run to approval is stricter
than the 180 s SLO. It is crossed from about 20 parallel runs on, which is queueing for model slots (table A).

## Finding F1 — one API process per database (not fixed: more than a day)
One process tops out at about 15 runs/s on fast models. With real models the slots bind long before that: at 6 s
a call, 8 ÷ (5 × 6 s) ≈ 0.27 runs/s, about 960 runs an hour. Going past one process needs more than adding
replicas. The code assumes one process in three places:
- **Live events stay in the process that runs the graph.** `RunManager.emit` hands events to that process's
  subscribers. A client following a running run through another replica gets the stored history, then only pings,
  even after the run has finished.
- **Start-up recovery fails every `running` run.** `RunManager.recover` marks all of them `error`, including runs
  that another live replica is executing.
- **Model slots are per process.** N replicas mean N × `max_concurrency` calls to the provider.

Proposed fix, about 2–3 days with tests:
1. Fan live events out through Postgres:
   - `NOTIFY run_events, '<run_id>:<seq>'` after each insert.
   - One `LISTEN` connection per replica feeds local subscribers, re-reading the event by `(run_id, seq)`.
   - Redis pub/sub is the alternative when `REDIS_URL` is set.
2. Give runs an owner:
   - Add `runs.owner` (instance id) and `runs.heartbeat_at`, refreshed while a run executes.
   - `recover` fails only runs whose heartbeat is older than a lease of 2–3 × the interval.
3. Size `max_concurrency` per replica as the provider budget ÷ replicas.

Until then, deployments run one API replica per database. The Helm chart of stage 15 must set `replicas: 1` for
the API, with no autoscaler on it, and point here.

## Caveats
- **Fake latency is constant.** Real calls vary and stream tokens, and providers return 429s and timeouts. The
  queueing shape holds, but tail latencies will be wider.
- **One machine.** k6, Postgres and the server share 11 cores, and Docker Desktop adds a network hop. A separate
  load generator would raise the CPU ceiling a little.
- **One candidate profile.** The data is the demo profile and a short offer that varies per iteration, so retrieval
  works over a small knowledge base. A larger profile makes the profile KB server's searches costlier, which is
  already its second-largest CPU use.
- **The fake provider's prices are placeholders.** Costs here only show that the accounting works. For real costs,
  see `docs/cost-model.md`.

## Reproduce
```bash
export LOAD_API_KEY=$(openssl rand -hex 24)
uv run python scripts/e2e_server.py --load --latency 2              # A; B: --latency 0.2; C: add --max-concurrency 64
loadtest/run.sh runs 10 60s                                          # then 20, 40 … (RUN_BUDGET_MS=5000 for B and C)
loadtest/run.sh graphql 20 30s && loadtest/run.sh sse 50 30s
curl -s -H "X-API-Key: $LOAD_API_KEY" http://127.0.0.1:8766/metrics/summary   # before stopping the server
```
The summaries land in `loadtest/results/` (git-ignored). Restarting the load server recreates its database.
