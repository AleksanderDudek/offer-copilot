# A backlog of runs

## Symptoms
- Many runs in `running` at once (`GET /metrics/summary` → `runs.by_status.running`, or the history page), and new
  runs take long to show their first step: `metric: time_to_first_event_p95_s` above its 1 s SLO.
- Every run slows down together (`alert: decision_slow`), not one task or one model.
- After a restart, runs that were in flight end in `error`: the API logs `log: marked interrupted runs as failed`
  with their number at start-up.

## Where to look
1. **How many and since when.**
   ```bash
   psql "$DATABASE_URL" -c "SELECT status, count(*), min(created_at) FROM runs GROUP BY status"
   ```
2. **Waiting for model slots.** Every run calls its models one after another, and each provider takes at most
   `config: config/models.yaml#providers.anthropic.max_concurrency` calls at once per API process. With 8 slots and
   2 s calls, one process finishes about 8 / (5 calls × 2 s) ≈ 0.8 runs a second; more runs than that queue, and the
   wait shows in each node's time (`GET /metrics/summary` → `nodes`) while each `event: llm_called` keeps its own
   short `latency_ms`. `docs/reports/load-test.md` measures where this sets in.
3. **The API process is busy.** One process runs every run's graph on one event loop: when `top` or `ps` shows it
   near 100 % of one core, every request slows down with the runs (`POST /runs` too, not only the run itself). The load
   test put this at about 15 runs a second with fast models, far above what the model slots allow with real ones.
4. **Waiting for the database.** Runs, their checkpoints and their events share one connection pool per API process.
   When it is exhausted, `POST /runs` and event replays slow down with the runs; `pg_stat_activity` shows the API's
   connections all busy:
   ```bash
   psql "$DATABASE_URL" -c "SELECT state, count(*) FROM pg_stat_activity WHERE datname = current_database() GROUP BY 1"
   ```
5. **Stuck, not slow.** A run whose last `event: node_started` is long past and has no `event: llm_called` or
   `event: tool_called` after it waits on something that does not answer: see [provider-errors.md](provider-errors.md)
   and [mcp-errors.md](mcp-errors.md).

## Fixes
- More throughput: the model slots bind first, so raise the provider's `max_concurrency` within its own rate limit.
  Do not add API replicas yet: one process serves one database until live events reach every replica and a
  restarting replica stops failing runs another one executes (finding F1 in `docs/reports/load-test.md`).
- Runs stopped by a restart can be retried from the run page; set a per-run spend cap (`setting: MAX_COST_PER_RUN_USD`)
  before retrying many at once.
