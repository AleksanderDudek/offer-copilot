# Provider timeouts and errors

## Symptoms
- `alert: fallbacks_frequent`: `metric: llm_fallback_rate` above 20 % (SLO 10 %).
- Runs end in `error` with a provider message; `metric: run_error_rate` rises.
- Costs jump: fallbacks often go to a larger model.

## Where to look
1. **Which model and why.** Every failed attempt logs `log: model failed, trying next` with `task`, `model` and
   `error` (the exception type and message), and the run gets an `event: llm_fallback` with the same fields. The
   `event: llm_called` of the call that finally answered has `fallback_index > 0` and the earlier `errors`.
2. **Kind of error.**
   - `TimeoutError`: the call took longer than its task's `config: config/models.yaml#tasks.writing.timeout_s`;
     compare with `field: latency_p95_ms` in `GET /metrics/summary` → `llm`.
   - 429 / rate limit: more calls in flight than the provider allows for the key; lower
     `config: config/models.yaml#providers.anthropic.max_concurrency`.
   - 401 / 403, "credit": the key (`setting: ANTHROPIC_API_KEY`) is wrong, revoked or out of credit. `GET /health` →
     `field: models.issues` lists tasks whose provider has no key.
   - 5xx / overloaded: the provider's side; the fallback chain is doing its job.
   - Validation errors after a repair round: the model's structured output no longer fits the schema (a model or
     prompt change); run the golden set.
3. **Which tasks are exposed.** `GET /models` shows each task's model and fallbacks for the active profile
   (`config: config/models.yaml#tasks.matching.fallbacks`); a task without fallbacks fails the run on the first error.

## Fixes
- A provider outage: switch the profile (`setting: MODEL_PROFILE`) or one task (`MODEL__<TASK>`) to another
  provider until it recovers; new runs pick it up, running ones keep their model.
- Timeouts on long offers: raise that task's `task: timeout_s`, or lower its `task: context_budget_tokens`.
- Spend: `setting: MAX_COST_PER_RUN_USD` stops a run that falls back into an expensive loop.
- A run that ended in `error` after a recoverable failure can be retried from the run page (`POST /runs/{id}/retry`).
