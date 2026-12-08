# 012 — Evals at scale, cost model, load tests and runbooks: design

## Context
Evals live in `evals/` (golden set, judge, ablations, model matrix, injection set, gate with `evals/baseline/`).
`config/cost_model.yaml` holds per-task token priors for `POST /runs/estimate`; `app/services/estimates.py` reads
per-task usage of past runs from `llm_called` events; `agentkit.llm.usage.compute_cost` prices tokens.
`GET /metrics/summary` reports SLOs from `config/slo.yaml` and alerts from `config/alerts.yaml`.
`scripts/e2e_server.py` (spec 011) runs the real app on fake models. `.github/workflows/evals.yml` is manual only.

## Approach

### Golden set (AC1, AC2)
Eight new YAML cases in the existing format, written in the style of the offers in docs/spec.md §11 (see the
requirement themes in §2): applied AI with evals and LLM-as-judge; AI senior with cost modelling and agentic SDLC;
mid AI engineer on Azure; prompt-regression and observability; FastAPI + React with LangGraph, Pydantic AI and
CrewAI; AI architect with REST + GraphQL and cloud; evals, cost and DevSecOps with Next.js; forward-deployed engineer
integrating legacy systems. Fictional companies; `source:` describes the style in words and `style_of:` names
the §11 offer (`nfj/<name>`, `jjit/<name>`; `v1` for the older cases), so a test can check that each of the nine
target offers has exactly one case. Expected statuses are set by reading the demo profile
(`data/profile.example/`) and the taxonomy, then checked against `profile_kb.graph_search` so a disagreement is a
deliberate judgement, not a slip.

`load_golden(private=True)` loads only `evals/golden/private/*.yaml` (git-ignored): those cases are labelled
against the user's real profile, the public ones against the demo profile, so one run never mixes them (it would
score half the cases against the wrong profile). The run's `meta.private` is true; `save()` writes it to
`evals/results/private/` and skips `write_report()`; the dashboard and the report read only `results/*.json`, and
`evals/gate.py` skips a private result even if one is copied there.

Baselines: `golden.json` (the full set, `aggregate.cases ≥ 14`, default profile) and `golden-smoke.json` (what a PR
runs: `--profile cheap` with three named cases — `jjit-senior-agentic-ai-engineer-claude` (agentic, English),
`pl-ai-engineer-mid-azure` (Polish, transferable skills), `senior-react-developer` (a poor fit, missing skills) —
`meta.only` stored sorted so the order of `--only` flags does not matter). `eval-gate.yml` runs the smoke subset and
requires `golden-smoke`; the full set runs nightly (AC9) and by hand.

### Cost model (AC3, AC4)
`scripts/cost_model.py` (pure functions + CLI):

```
usage source ──► per task: calls, input, output, cache tokens per run (mean)
models.yaml  ──► per profile: the model each task resolves to (ModelSpec with prices, caps)
             ──► cost/run = Σ_task compute_cost(spec, tokens)        (+ cache scenario, + self-hosted)
             ──► markdown tables (stdout, or --write into docs/cost-model.md between markers) and --json
```

- Sources: `--from-evals [file]` (default: the latest full, non-private golden result, preferring one whose profile
  is not `local` — a 2B model's token counts are a poor stand-in for a cloud model's; a `local` result is used only
  when there is no other, and the report says so), `--from-db` (`llm_called` events of finished runs in the last
  `--days`, including their cache-read and cache-write tokens), else the priors. The `judge` task is eval-only and
  left out of every source. The report's first line names the source.
- Profile resolution uses the same resolver as runs and `/runs/estimate`
  (`ModelsConfig.effective_tasks(profile, env={})` + `spec_for`), so the model shown is the one a run would call;
  `env={}` keeps a developer's `MODEL__*` variables out of the report.
- Cache scenario: for tasks whose model has `prompt_caching` and a `price_cache_read`, `cache_read = s × input`.
  Cache writes are left out (steady state: a cached prefix is written once per TTL, negligible per run) and the
  document says so.
- Self-hosted: `--gpu-usd-hour`, `--tokens-per-s` (aggregate decode throughput), `--prefill-ratio` (input tokens
  cost this fraction of an output token), `--utilisation`, `--runs-per-month`. GPU-seconds/run =
  (output + prefill × input) / throughput / utilisation; cost/run = GPU-seconds / 3600 × price. GPUs for a monthly
  volume = ceil(volume × GPU-seconds / (730 × 3600)). A GPU is paid by the hour whether busy or not, so the
  self-hosted monthly cost is GPUs × 730 × price. Break-even volume per API profile = the smallest volume V at which
  GPUs(V) × 730 × price ≤ V × API cost per run (found by stepping GPU count: V = n × 730 × price / API cost,
  checked against n GPUs' capacity), shown only for profiles that cost more than $0 a run; "never" when the
  self-hosted cost per run at full capacity is not below the API's.

### Simulated latency (AC5)
`FakeChatModel.latency_s: float = 0.0`. Async paths sleep with `asyncio.sleep` before answering: `_agenerate`,
`_astream` (latency before the first chunk), the structured-output runnable (`RunnableLambda(func, afunc)`), and the
Pydantic AI `FunctionModel` wrapper (async function). Sync paths `time.sleep`. Zero keeps today's behaviour.
`FakeChatModel.max_calls: int | None` keeps only the newest calls in `calls` (the load server sets it; tests keep
the full log). One latency applies to every call: the load report states it and sets it from the per-task
`latency_p95_ms` of real runs in `GET /metrics/summary` (the slowest task's p95, so the simulation errs slow).

### Load server and scenarios (AC6, AC7)
`scripts/e2e_server.py --load [--latency 2.0] [--api-key-env LOAD_API_KEY] [--host 0.0.0.0] [--max-concurrency 8]`:
no web build needed,
`API_KEYS` set from the environment (a key is needed anyway: k6 runs in a container, which is not a local caller),
`rate_limit_reads_per_minute` and `rate_limit_writes_per_minute` raised to 1 000 000, fake model latency set on both
fakes, `max_calls` bounded, and the fake provider given `max_concurrency: 8` like the cloud providers in
`config/models.yaml`, so the API queues model calls the way it would in production (`--max-concurrency` lifts the
cap to find the API's own limit). Same throw-away database guard and environment cleaning as for e2e.

`loadtest/` (k6, run with the `grafana/k6` image, so nothing is installed on the host):
- `runs.js` — `POST /runs` → `GET /runs/{id}/events` (the SSE response ends when the run rests; k6 records the
  whole response, so its duration is time-to-decision) → resume approve; ramps virtual users; thresholds on errors
  and per-request p95, tagged per request type.
- `graphql.js` — `runs(limit: 20)` with the nested fields the history page reads (match score, usage), and
  `run(id)` with its match and usage; p95 and error thresholds.
- `sse.js` — many concurrent replays of one finished run's events (`after=0`).
- `common.js` — base URL, key header, checks.
`make`-free: `loadtest/run.sh <scenario> [vus] [duration]` wraps the docker call. After a run,
`GET /metrics/summary` gives first-event and time-to-decision p95 from the server's side.

### Runbooks (AC8)
`docs/runbooks/{README,slow-run,provider-errors,mcp-errors,run-backlog}.md`. Each names its signals in a
machine-readable way: `` `log: <message>` ``, `` `event: <type>` ``, `` `alert: <name>` ``, `` `config: <file>#<key>` ``,
`` `metric: <name>` ``. `tests/unit/test_runbooks.py` extracts them and checks each exists (log messages and event
types in the Python sources, alert names in `config/alerts.yaml`, keys in the named config file, metric names in
the metrics service).

### Nightly (AC9)
`evals.yml` gains `schedule: cron "17 2 * * *"` next to `workflow_dispatch`. A scheduled run has no inputs, so every
input is read with a default (`inputs.max_cost || '3'`, `inputs.profile || 'cheap'`). Jobs: `offline` (always),
`golden` (a step checks `ANTHROPIC_API_KEY` through `env:` and emits `::warning::` and skips when it is empty; graph
from the rules extractor; report only, no gate), `load-smoke` (Postgres service, load server,
`loadtest/run.sh runs 5 30s`). Results go to artifacts, never committed by CI. `tests/unit/test_workflows.py`
parses the YAML.

## Interfaces
- Python: `evals.common.load_golden(directory=GOLDEN_DIR, only=None, private=False) -> list[GoldenCase]` (private:
  only the private cases)
- Python: `scripts.cost_model.usage_from_evals(path) -> RunUsage`, `usage_from_db(pool, days) -> RunUsage`,
  `price(usage, profile, cache_share=0.0) -> ProfileCost`, `self_hosted(usage, gpu) -> float`,
  `render(report) -> str`
- CLI: `uv run python scripts/cost_model.py [--from-evals FILE | --from-db] [--cache-share 0.5] [--gpu-usd-hour 1.2
  --tokens-per-s 1500 --prefill-ratio 0.1 --utilisation 0.5 --runs-per-month 1000] [--write] [--json]`
- CLI: `uv run python scripts/e2e_server.py --load --latency 2 --host 0.0.0.0` with `LOAD_API_KEY` set
- Shell: `loadtest/run.sh runs|graphql|sse [vus] [duration]`

## Data
No migrations. New files: 8 golden cases, `evals/baseline/golden-smoke.json`, `docs/cost-model.md`,
`docs/reports/load-test.md`, `docs/runbooks/*`, `loadtest/*`. `.gitignore`: `evals/golden/private/`,
`evals/results/private/`.

## Alternatives considered
| Option | Why not |
|---|---|
| Locust | A Python dependency tree (gevent) in the project for a tool used by hand; k6 runs from its image |
| A home-made asyncio load driver | Less to learn, but no ramping, thresholds or summaries; k6 is what clients use |
| Cost model inside `/runs/estimate` | The estimate answers "this run"; the cost model answers "this workload at scale" with what-ifs |
| Real offers in the repo | Third-party text and a real profile (ADR 0015) |

## Risks and mitigations
- Fake-provider latency is constant; real providers have a long tail → the report says so and uses the measured
  p95 per task from `/metrics/summary` of real runs as the latency to simulate.
- Docker on macOS reaches the host through `host.docker.internal`, not loopback → the load server needs an API key
  (realistic anyway) and may bind `0.0.0.0` on a dev machine only.
- Expected statuses are judgement calls → each new case notes the doubtful ones in `optional:` so they are not
  scored.
- The 2B local model is noisy (DECISIONS 52) → the golden results quoted in docs come from two runs.
- 14 cases change the aggregates the baseline was set on → `golden.json` keeps the spec thresholds (not measured
  values) until a full cloud run exists; the smoke baseline starts at the same thresholds and is moved only with a
  reviewed `gate.py --update`.
- Three smoke cases are a small sample: one noisy case moves an aggregate by a third → the smoke gate checks
  extraction and statuses (deterministic enough) at the spec thresholds and grounding/coverage at the same; a
  failure is re-run once before anyone looks for a cause (DECISIONS 52).

## ADRs
- None: k6 and the cost-model method are recorded in `docs/DECISIONS.md`.
