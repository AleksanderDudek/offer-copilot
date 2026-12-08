# A slow run

## Symptoms
- `alert: decision_slow` on the dashboard: `metric: time_to_decision_p95_s` above its threshold (SLO 180 s,
  alert 300 s, `config: config/slo.yaml#targets`).
- A run page shows one step running for minutes; a user reports the draft "never comes".

## Where to look
1. **Which node.** `GET /metrics/summary` → `nodes`: p95 per node against its budget
   (`config: config/slo.yaml#node_latency_ms`); `field: over_budget` set to true names the slow step. For one run, the
   `event: node_started` and `event: node_finished` pairs in `run_events` give each step's time.
2. **Which model call.** `GET /metrics/summary` → `llm`: `field: latency_p95_ms` per task and model; in one run, every
   `event: llm_called` carries `latency_ms`, `model` and `fallback_index`. A call above its task's
   `config: config/models.yaml#tasks.matching.timeout_s` (per task) times out and falls back: see
   [provider-errors.md](provider-errors.md).
3. **Waiting, not working.** Calls wait for a provider slot when more are in flight than
   `config: config/models.yaml#providers.anthropic.max_concurrency` allows: the wait is not in `latency_ms` but is in
   the node's time. Many runs at once ([run-backlog.md](run-backlog.md)) look like slow runs.
4. **Long answers.** `log: model output hit max_tokens` means a call wrote up to its limit (slow, and the answer may
   be cut); matching that loops over research turns shows as many `event: tool_called` between two
   `event: llm_called`.
5. **Tools.** `event: tool_called` carries `ms` per MCP call; a slow `profile_kb` search points at the database or
   the embeddings model ([mcp-errors.md](mcp-errors.md)).

## Fixes
- One task slow on one model: move it to a faster model for the profile (`config: config/models.yaml#profiles.fast`,
  or `MODEL__<TASK>` for one deployment) and check the golden set (`evals/run_evals.py --profile fast`).
- Slots exhausted: raise the provider's `max_concurrency` only within the provider's own rate limit; otherwise
  queueing is the right behaviour. One API process serves one database today: a second replica would neither stream
  live events of runs it does not execute nor leave them alone when it restarts (finding F1 in
  `docs/reports/load-test.md`), so capacity beyond one process waits for that fix.
- Cut answers: raise the task's `task: max_tokens` or shorten its context (`task: context_budget_tokens`).
- Matching research loops: `setting: MATCHING_BATCH_SIZE` trades calls for longer prompts.
