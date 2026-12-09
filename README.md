# Offer Copilot

A multi-agent assistant for job applications. Paste a job-offer link or text; it extracts the requirements,
checks each one against a **knowledge graph of your own experience** (direct / transferable / missing — with
evidence and graph paths), writes a **tailored CV and recruiter message** using only facts from your profile,
has them **reviewed by a second agent**, and waits for **your approval** before saving the application.

Built with **Claude + LangGraph + Pydantic AI + MCP + hybrid RAG/GraphRAG**, a **provider-agnostic model layer**
(pick the provider and model per task: Anthropic, OpenAI, Google, OpenRouter, Microsoft Foundry on Azure, local
Ollama), guardrails against prompt injection and for personal data, OpenTelemetry traces, an eval gate in CI, and
deployment to Kubernetes (kind, GKE, AKS). It is built spec-first with coding agents, and the repository measures
how that goes ([How it is built](#how-it-is-built)).

![Match view](docs/img/ui-match.jpg)

## Why a graph and not just RAG

Plain retrieval answers "which paragraph looks like *LangGraph*?". Matching a person to an offer needs relations:
*where did I use X, with what result*, and *what do I have instead of X*. The profile is turned into a graph of
skills, projects, achievements, roles and companies — every node and edge carries the chunk it came from — so a
requirement the candidate lacks can still be an honest **transferable** match:

```
LangGraph —SUBSKILL_OF→ LangChain —USED_IN→ Support Copilot
```

On the 14-offer golden set, retrieval alone (no LLM) gets **100 %** of requirement statuses right with GraphRAG
versus **81 %** with plain hybrid RAG — and **100 % vs 0 %** on transferable skills
([`evals/report.md`](evals/report.md)).

## Architecture

```mermaid
flowchart LR
  UI[Web UI] -->|REST + SSE| API[FastAPI]
  API --> G
  CLI[CLI: run_offer.py] -->|in process| G
  subgraph G[LangGraph]
    S[supervisor] --> A[offer_analyst] --> M[profile_matcher] --> W[writer] --> R[reviewer]
    M -- "quick check" --> Q[triage ⏸] -- "write" --> W
    R -- "issues, < 2 rounds" --> W
    R --> H[human_approval ⏸]
    H -- "request changes" --> W
  end
  G -->|"get_structured(task)"| L["Model router<br/>config/models.yaml"]
  L --> P1[Anthropic] & P2[OpenAI / OpenRouter] & P3[Google] & P4[Azure Foundry] & P5[Ollama]
  G -->|MCP| O[mcp-offers] & K[mcp-profile-kb] & T[mcp-tracker]
  K & T --> DB[(PostgreSQL<br/>pgvector · tsvector · KG tables · checkpoints · audit log)]
  CC[Claude Code / MCP clients] -->|MCP| LA[mcp-legacy-ats<br/>SOAP + SFTP adapter]
  G -.->|OpenTelemetry| TR[Langfuse / any OTLP backend]
```

| Agent | What it does |
|---|---|
| **supervisor** | Classifies the input (URL / offer text / not an offer) deterministically; asks a model only when the text is ambiguous. Owns the routing policy. |
| **offer_analyst** | Fetches (allow-listed, SSRF-safe) and parses the page or upload via MCP — JSON-LD `JobPosting` when present — screens it for prompt injection, and extracts an `OfferSpec` with a Pydantic AI agent; skills are canonicalised through the taxonomy. |
| **profile_matcher** | `graph_search` per requirement in parallel; a bounded tool-calling research loop only for requirements with no evidence; one structured assessment. A verdict without cited evidence is downgraded. |
| **writer** | CV (markdown) + ≤120-word message in the offer's language, from the base CV and evidence only. |
| **reviewer** | Deterministic checks (length, language, coverage, claiming missing skills) + LLM grounding review; failed drafts go back to the writer (max 2 rounds). |
| **triage** | Quick check only: stops after matching (`awaiting_triage`) until you decide whether a draft is worth writing. |
| **human_approval** | `interrupt()` — approve (with your edits), reject, or request changes with feedback. Saves to the tracker via MCP. |

Agents reach data and the network **only through MCP tools**; no code creates a model client except the router. A test
that reads the graph's imports enforces both for the agents. The reusable parts — the model layer, the MCP gateway,
context budgeting and isolation, tracing and the SDLC metrics — live in [`agentkit/`](agentkit/), which imports
nothing from the application (ADR 0005). Architectural decisions are ADRs in [`docs/adr/`](docs/adr/README.md),
smaller ones are in [`docs/DECISIONS.md`](docs/DECISIONS.md); the specification (Polish) is
[`docs/spec.md`](docs/spec.md), and each feature has its own spec in [`specs/`](specs/).

## Quick start (Docker)

```bash
cp .env.example .env          # add ANTHROPIC_API_KEY (or set MODEL_PROFILE=local, see below)
echo "MCP_AUTH_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> .env
docker compose up -d          # postgres → bootstrap (ingest + knowledge graph) → 3 MCP servers → API
open http://127.0.0.1:8000
```

Without any API key: `MODEL_PROFILE=local` in `.env`, then `docker compose --profile local up -d` and
`docker compose exec ollama ollama pull qwen3.5:2b` (or point `OLLAMA_BASE_URL` at an Ollama on the host:
`http://host.docker.internal:11434`). Local models are slow and much weaker, but the whole pipeline runs offline.

The demo profile (a fictional engineer) lives in `data/profile.example/`. Upload your own CV, project list or notes
in the app, or put MD/TXT/PDF/DOCX files in `data/profile/` (git-ignored; only the API writes there) and rebuild:
`docker compose run --rm bootstrap`.

## Local development

```bash
uv sync
docker compose up -d postgres
uv run python scripts/ingest.py                       # profile → chunks → embeddings (fastembed, multilingual)
uv run python scripts/build_graph.py                  # knowledge graph (LLM extractor; falls back to rules)
uv run uvicorn app.main:app_factory --factory --reload
# or straight from the terminal, streaming every tool and model call with its cost:
uv run python scripts/run_offer.py https://justjoin.it/job-offer/... [--profile local] [--approve]
```

Quality gates (unit tests need no keys — models are faked through the same router; integration tests use the compose
Postgres and spawn the real MCP servers; `uv run pytest -m live` calls real models and needs keys):

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy agentkit app kg retrieval mcp_servers && uv run pytest
```

## Web UI

`web/` is a Next.js + TypeScript app built as a static export that the API serves at `/` (one origin, one image;
ADR 0009). Without a build, `/` serves the older bundled page.

```bash
cd web && pnpm install
pnpm dev                 # http://127.0.0.1:3000, API calls proxied to http://127.0.0.1:8000 (API_ORIGIN)
pnpm build               # web/out, served by the API at http://127.0.0.1:8000 (WEB_DIR)
```

- **New run** — paste a URL or the offer text, or upload a file; *Quick check* (analysis and match, then you
  decide whether to write) or *Full application*; the model profile, per-task overrides and a live cost estimate.
  Hints say what is missing first (database, model keys, your own profile).
- **Run** — a timeline of the steps with their time and cost, the running cost, an activity log of tool and model
  calls, the match (each requirement as icon + word + colour, with its evidence and graph path), the draft as the
  writer writes it, then an editor with a live preview: approve (with your edits), ask for changes or reject. The
  tab title and an optional browser notification say when a decision waits; the CV prints on its own (save as PDF).
- **History**, **Tracker** (move an application along), **Profile** (your documents, upload, delete, re-index
  progress) and **Dashboard** (cost and latency per task and model, SLOs, alerts, latest evaluations).
- With `API_KEYS` set, the UI asks for a key on the first 401 and keeps it in this browser only (`X-API-Key`).
- Offer text and model output are shown as text: Markdown without HTML or images, links only `http(s)`.

Gates in `web/`: `pnpm lint && pnpm typecheck && pnpm test && pnpm check:api && pnpm build`. The API types come
from the app's OpenAPI document (`uv run python scripts/export_openapi.py` → `web/openapi.json` → `pnpm gen:api`);
`check:api` and `export_openapi.py --check` fail when they are stale. `pnpm test:e2e` runs Playwright against the
real app on fake models (`scripts/e2e_server.py`, its own database `copilot_e2e`): paste an offer → approve with
an edit → tracker, quick check → write, and an axe check of every page.

## Your profile

Markdown with optional front matter (`type: cv | projects | skills | preferences`). The LLM extractor reads any
prose; the rules extractor (used without a key) also understands these conventions:

```markdown
## Project: Support Copilot
- **Company:** Fintera
- **Role:** Lead AI Engineer
- **Stack:** Python, LangChain, PostgreSQL, pgvector, Claude API
- **Domain:** Customer support

What it does, in a paragraph.

**Achievements**
- Cut average handling time by 32% across 120 support agents.
```

`data/taxonomy/skills.yaml` maps aliases to canonical skills (`k8s → Kubernetes`) and parents
(`LangGraph → LangChain`), which is where *transferable* comes from. Extend it for your field.

## Choosing models per task

Every LLM call names a **task**; `config/models.yaml` maps tasks to `provider:model`:

```yaml
tasks:
  matching: { model: "anthropic:claude-sonnet-5-5", requires: [tools, structured_output], effort: medium,
              fallbacks: ["anthropic:claude-opus-5-5"] }
```

- **Layering:** `tasks` → `profiles[MODEL_PROFILE]` (`cheap`, `quality`, `fast`, `local`, `azure`) → env
  `MODEL__MATCHING=…` → per-run `model_overrides` (API or the UI's *Advanced* panel). `a:x|b:y` gives an override
  its own fallback.
- **Capabilities** are checked at startup: a task's `requires` must be met by its model *and* every fallback.
  `temperature`/`effort` are sent only to models that accept them (Claude 5.5 rejects `temperature`).
- **Fallbacks** on 429/5xx/timeouts/refusals/missing keys/unparseable output; every paid attempt is a `UsageRecord`
  with tokens, cache hits and USD cost (per run in the UI and `GET /runs/{id}`). Runs stop at `MAX_COST_PER_RUN_USD`.
- **Optimise per task:** `uv run python evals/model_matrix.py --task matching --models a:x,b:y` → quality × cost ×
  latency table in `evals/report.md`.
- **Concurrency per provider:** `providers.<name>.max_concurrency` bounds the calls in flight (Ollama 2, hosted 8);
  offers with more than `MATCHING_BATCH_SIZE` (12) requirements are matched in parallel batches.

## Latency

- The writer's draft streams to the UI while it is written (`draft_delta`); personal-data placeholders are restored
  before any text leaves the server.
- `mcp-profile-kb` caches `search` / `graph_search` / `global_search` under an index version that every write to
  the profile or graph tables bumps (a profile change never serves stale results, and a deleted profile leaves
  the cache within seconds); query embeddings are cached in process. `mcp-offers` caches fetched pages (up to
  256 KB) for an hour per URL and fetch policy. Redis when the server has `REDIS_URL` (e.g. local stdio mode with
  `.env`), size-bounded process memory otherwise (compose), off with `CACHE_BACKEND=none`.
- Budgets and targets: `config/slo.yaml`; `GET /metrics/summary` shows where time and money go.

## Observability

Every run is a trace: a span per graph node, the tool and model calls under it, tokens, cost, latency and the
prompt name and version of each generation (OpenTelemetry, ADR 0008). Traces go to Langfuse
(`docker compose -f deploy/observability/langfuse.compose.yml up -d` for a local one) or to any OTLP backend
(`docker compose --profile observability up -d` starts Jaeger; set `TRACING_EXPORTER=otlp` and the OTLP endpoint as
in the observability guide). A guardrail's action shows as a span event with the
rule and a masked value, never the raw contact data. With Langfuse, each decision on a draft becomes a score on its
trace. Setup and what was verified:
[`docs/observability.md`](docs/observability.md).

## Evaluation

| Script | Measures |
|---|---|
| `evals/run_evals.py` | Golden set (14 offers, EN/PL: the v1 offers plus one synthetic counterpart of each target offer in `docs/spec.md` §11): extraction precision/recall, status accuracy (incl. transferable), LLM-judge grounding, coverage, cost/run, p95 latency. Exits non-zero below the spec's thresholds. `--private` runs only your real offers from `evals/golden/private/` (git-ignored, labelled against your real profile; results stay in `evals/results/private/`). |
| `evals/rag_ablation.py` | GraphRAG vs plain hybrid RAG — retrieval-only (free, no LLM) or the full pipeline. |
| `evals/model_matrix.py` | One task across several models. |
| `evals/injection_eval.py` | Prompt-injection set (35 cases, several languages and techniques): recall, false positives, canary survival — heuristics alone (free) or through the real pipeline. |
| `evals/chunking_experiment.py` | Chunking strategies against retrieval queries (free; fastembed by default, `--embeddings hash:256` as in CI). |
| `evals/gate.py` | The newest results against `evals/baseline/*.json`. On a pull request that touches prompts, configuration, the graph, guardrails, agentkit, retrieval or evals, the keyless checks always run; with the `ANTHROPIC_API_KEY` secret it also runs the three-case smoke subset on the `cheap` profile (`golden-smoke.json`). The full set runs nightly with the key (`.github/workflows/evals.yml`, with the keyless evals and a load smoke). |

Results accumulate in `evals/results/*.json`; [`evals/report.md`](evals/report.md) is regenerated each time.
Current state: see [Status](#status).

## Cost, load and operations

- **Cost model** — [`docs/cost-model.md`](docs/cost-model.md): cost per run and per 1 000 runs for every model
  profile, with prompt caching and against a self-hosted GPU, from measured usage
  (`uv run python scripts/cost_model.py --help`).
- **Load tests** — [`docs/reports/load-test.md`](docs/reports/load-test.md): k6 scenarios in `loadtest/` (parallel
  runs, GraphQL reads, SSE replays) against the real API on fake models with a set latency:
  `export LOAD_API_KEY=...`, `uv run python scripts/e2e_server.py --load`, then `loadtest/run.sh runs 10 60s`. One API
  process carries about 0.8 runs/s with 2 s model calls (the 8 model slots bind first), and every SLO holds in that
  production-like pass; with 0.2 s calls and the slots lifted it tops out at about 15 runs/s on one core. Run one API
  replica per database for now (finding F1 in the report).
- **Runbooks** — [`docs/runbooks/`](docs/runbooks/README.md): a slow run, provider errors, MCP errors, a backlog of
  runs; from the symptom to the signal (alert, metric, event, log line) and the fix. A test keeps every named
  signal in step with the code.

## Deploying to Kubernetes

The Helm chart in `deploy/helm/offer-copilot` runs the API (one replica: finding F1), the three MCP servers over
stateless HTTP (2–4 replicas each), Valkey, and, on kind, Postgres. Pods are hardened, ingress and egress are
limited by network policies, and secrets are only referenced. The guide is [`docs/deploy.md`](docs/deploy.md); the
decisions are in ADR 0018.

```bash
make k8s-up      # kind cluster, image, Secret (generated, never printed), chart, smoke test
make k8s-down
make helm-check  # lint, render, kubeconform, chart tests
make tf-check    # Terraform fmt/validate/test with mock providers, tflint
```

`deploy/terraform/gcp` builds staging on GKE Autopilot with Cloud SQL, Secret Manager, Artifact Registry, GCS buckets,
Cloud Armor, and an identity per workload. `.github/workflows/deploy.yml` checks the chart and the module on every
pull request and runs kind when the cluster's contents change. Once the repository variables for a GCP project are
set, a push to `main` deploys to staging without a stored key (Workload Identity Federation). The GKE path is checked
offline; it has not been applied to a real project from this repository.

### On Azure

Four optional adapters keep a client's data in their Azure tenant. Each has its own switch, and Postgres stays the
system of record:

| Need | Switch | Azure service |
|---|---|---|
| Models | `MODEL_PROFILE=azure`, `MODEL_PROVIDERS=azure` | Microsoft Foundry (OpenAI v1 endpoint) |
| Uploaded offers | `BLOB_STORE=azure` | Blob Storage |
| Scanned PDFs (OCR) | `DOCUMENT_PARSERS=builtin,azure_document_intelligence` | Document Intelligence |
| Profile search | `RETRIEVAL_BACKEND=azure_ai_search` | Azure AI Search, synced on every ingest; hits are read back from Postgres |

Without keys they sign in with Microsoft Entra ID (workload identity on AKS). Install the SDKs with
`uv sync --extra azure`; build the image with `--build-arg EXTRAS=azure`. `deploy/helm/offer-copilot/values-azure.yaml`
is the AKS overlay. [`docs/azure.md`](docs/azure.md) covers the resources, a role per identity, what stays in the
tenant, costs, retention and troubleshooting; the decision is ADR 0019.

## API

OpenAPI: `http://localhost:8000/docs`. Errors are `{"detail": "<one sentence saying what to do>"}`.

| | |
|---|---|
| `POST /uploads` | Multipart `file` (PDF, DOCX, MD, TXT, saved HTML; ≤ `UPLOAD_MAX_BYTES`) → `{file_ref, filename, size_bytes, sha256}`; the same bytes return the same `file_ref` |
| `POST /runs` | `{input \| file_ref, mode: full\|quick, model_profile?, model_overrides?, options: {retrieval_mode, research, auto_approve}}` → `{run_id}`; *quick* stops after matching (`awaiting_triage`) |
| `POST /runs/estimate` | `{mode, model_profile?, model_overrides?}` → expected cost (low / expected / high) and time per task, from recent runs or `config/cost_model.yaml` |
| `GET /runs/{id}/events` | SSE: `node_started/finished` (time, cost), `tool_called`, `llm_called` (task, provider, model, tokens, cost), `llm_fallback`, `guardrail_triggered`, `draft_delta` (the draft while the writer writes it: `{revision, attempt, text}`), `awaiting_triage`, `awaiting_approval`, `done`, `error`. Replayable with `?after=<seq>` or `Last-Event-ID`; `draft_delta` is live-only (no id, never stored or replayed). |
| `GET /runs/{id}` | State: offer, match report, evidence, draft, review, cost per task and model |
| `POST /runs/{id}/resume` | approval: `{action: approve\|reject\|revise, edits?, feedback?}` (or the spec's `{approved, edits}`); triage: `{action: draft\|stop}` |
| `POST /runs/{id}/retry` | Continue a failed run from its last checkpoint |
| `DELETE /runs/{id}` | Delete a run with its events, checkpoints and offer file (one content-free audit row stays) |
| `GET /runs`, `GET /runs/{id}/cv.md` | History; CV download |
| `GET /applications`, `PATCH /applications/{id}` | Tracker (draft → sent → interview → offer / rejected) |
| `GET /profile/documents` | Your profile documents (type, chunks, updated), demo or own profile, re-index progress |
| `POST /profile/documents`, `DELETE /profile/documents/{id}` | Add (`?replace=true` to overwrite) or remove a CV / project list / notes; re-indexes |
| `DELETE /profile`, `GET /profile/rebuild` | Delete the whole profile and everything derived from it; re-index progress |
| `GET /audit` | Audit trail (who did what; no content) |
| `GET /metrics/summary?days=7` | Cost and latency per task × model, time to decision, fallback / reviewer-failure / guardrail rates, SLOs (`config/slo.yaml`), firing alerts (`config/alerts.yaml`), latest eval results |
| `GET /models`, `GET /health`, `GET /healthz`, `GET /readyz` | Task → model mapping; DB, MCP, models, knowledge base; liveness and readiness (public; readiness checks the database) |
| `POST /admin/rebuild-index`, `POST /admin/retention` | Re-index the profile; run the retention sweep now (Bearer `ADMIN_TOKEN`) |

### GraphQL

`/graphql` (Strawberry) serves integrations that want nested data in one request, over the same services, access
rules and audit as REST (values are the REST values; field names camelCase). GraphiQL opens at
`http://localhost:8000/graphql` in local mode.

```graphql
query ($id: ID!) {
  run(id: $id) {
    status
    offer { title company }
    match { overallScore requirements { requirement status evidence { chunkId text } path { rendered } } }
    usage { total { costUsd } }
  }
  runs(limit: 10) { runId status detail { match { overallScore } } }   # details load in one batch
}
mutation { resumeRun(id: "…", action: "approve", edits: { recruiterMessage: "…" }) { runId status } }
subscription { runEvents(id: "…") { seq type ts data } }   # the SSE events; draft_delta has seq: null
```

Mutations: `startRun`, `resumeRun`, `updateApplicationStatus`; errors carry `extensions.code` (`NOT_FOUND`,
`CONFLICT`, `INVALID_INPUT`, `CONFIG_ERROR`, `RATE_LIMITED`, `UNAUTHENTICATED`, `UPSTREAM_ERROR`), anything unexpected
is masked. Subscriptions use `graphql-transport-ws`; with API keys, send the key in the handshake headers or in
`connection_init` (`{"Authorization": "Bearer <key>"}`). Queries and mutations go over `POST` only; the WebSocket
carries subscriptions only. Limits: depth 10, 15 aliases, 2 000 tokens, 10 subscriptions per connection; schema
introspection is on in local mode and off with API keys (`GRAPHQL_INTROSPECTION` overrides). Uploads go through
`POST /uploads` (then `fileRef`).

**Access.** Without `API_KEYS` the API runs in *local mode*: it serves only clients on `LOCAL_NETWORKS` that call it
as `localhost` (a `Host` check against DNS rebinding) — nothing to configure on your own machine. Set
`API_KEYS=id:key,...` to call it from elsewhere (`Authorization: Bearer <key>` or `X-API-Key`); audit rows then
name the key id. Every caller is rate limited per minute (reads and writes separately; Redis-backed in compose); a
GraphQL request counts as one read, plus one for every 10 run details it loads, each subscription as one read and
each mutation as one write. Responses forbid framing (`X-Frame-Options: DENY`, `frame-ancestors 'none'`).

**Your data.** Profile documents are managed in the app (or as files in `data/profile/`). `DELETE /profile` and
`DELETE /runs/{id}` remove your data and everything derived from it; `RETENTION_DAYS` / `AUDIT_RETENTION_DAYS`
delete old finished runs and audit rows automatically.

## Security notes

Local mode answers only this machine and refuses changes sent by other web sites; behind a reverse proxy or a tunnel
it refuses everything — set `API_KEYS` before exposing the API. Offer pages are fetched only from
allow-listed job boards, every redirect is re-checked and private addresses are refused. Uploaded files must match
their type (a renamed binary is refused) and are size-capped before the body is read.

Offer text is untrusted. It is scanned for prompt injection (heuristics, then a model check of the flagged excerpt
only); by default an instruction aimed at the model is cut out and the run goes on, or the run stops, as configured in
`config/guardrails.yaml`. What remains is treated as data (`<untrusted_offer>`), never as instructions; the matcher
never sees it raw; the knowledge graph is built from your profile only. Personal data is pseudonymised before it
reaches a hosted provider (every provider but Ollama, vLLM and Azure, `config/guardrails.yaml`), and other people's
contact details never reach the CV or the message. The UI renders model output as DOM text, never as HTML. Writer and
reviewer have no tool that writes; the tracker changes only after your decision, and every change and decision is
audited.

## Security and governance

- [OWASP Top 10 for LLM Applications](docs/security/owasp-llm.md): each risk, the mechanisms against it, the tests
  that prove them and what is left.
- [Risk register](docs/governance/risk-register.md), [data retention](docs/governance/data-retention.md) (what is
  stored, for how long, how it is deleted, what the audit log records), [model card](docs/governance/model-card.md)
  and [AI Act assessment](docs/governance/ai-act-assessment.md).
- Every reference in these pages to a test, a piece of code, a config key, a table or an audited action is checked
  by `tests/unit/test_governance_docs.py`: renaming the thing fails the build instead of leaving the page wrong.
- Before you run it for someone else: set `RETENTION_DAYS` and `AUDIT_RETENTION_DAYS`, set `API_KEYS` (every key
  sees every run: risk R13), and use the `local` profile or a provider with a zero-retention agreement for real
  profiles.

## How it is built

- [Way of working](docs/agentic-sdlc.md): spec first, one task per commit, reviewer subagents, the conventions the
  metrics read; [AI engineering standards](docs/ai-engineering-standards.md): when agent output is accepted and
  which paths always need a person.
- [SDLC metrics](docs/reports/sdlc-metrics.md), generated from the repository by `scripts/sdlc_metrics.py`: lead time
  per spec, review findings, the eval trend, and on request pull requests and LLM cost.
- [Blueprints](docs/blueprints/README.md): the model layer, MCP-only data access, the eval gate and the agentic SDLC
  kit, as patterns to take to another system.
- Presales: [discovery template](docs/presales/discovery-template.md),
  [two-hour architecture workshop](docs/presales/workshop-agenda.md) and an
  [eleven-minute demo script](docs/presales/demo-script.md).
- For coding agents: one [constitution](docs/constitution.md) generates `CLAUDE.md`, `AGENTS.md` and the Copilot
  instructions (`scripts/gen_agent_rules.py`; a test fails when they drift). `.claude/` holds the skills
  (`new-spec`, `add-llm-task`, `add-mcp-tool`, `run-evals`, `write-adr`), the reviewer subagents, the commands and
  the hooks (format and fast tests after an edit, a secret scan before a commit). `.mcp.json` gives an agent the
  project's own MCP servers.

## Status

All stages of the v3.1 plan in [`docs/spec.md`](docs/spec.md) §16 are implemented (0–17; stage 18 is the optional
stretch). The v3 work went through feature specs in [`specs/`](specs/) (001–016) with reviewer subagents; the [SDLC
report](docs/reports/sdlc-metrics.md) shows the history, including which reviews recorded their findings. 1 237 tests
run without keys — unit, integration with real Postgres and real MCP servers, HTTP end to end, Helm chart and
Terraform checks (the integration tests need the compose Postgres, the chart tests `helm`) — and Playwright covers the
web UI on fake models. The pipeline was run live end to end on a local model (Ollama) with the real MCP servers, the
offer parser against live Just Join IT pages, the full stack in `docker compose`, and a full API run traced into
Langfuse. The chart installs on kind with a smoke test (`make k8s-up`, also a CI job); GKE and AKS deployments are
checked offline (rendered, validated, scanned), not applied to a real cloud project from this repository.

Evaluation so far ([`evals/report.md`](evals/report.md)) ran on a **2B local model for every task** (Ollama),
including the judge, because no model key with credit was available during the build. Such a run is a smoke test,
not a verdict (DECISIONS 52):

| | 14 offers, 2B local model (13 completed; judge scored 11) | 6 offers, 2B local model | Spec threshold |
|---|---|---|---|
| Extraction F1 | 0.82 ⚠️ | 0.93 | ≥ 0.85 |
| Status accuracy (direct / transferable / missing) | 81 % (transferable 73 %) | 94 % (transferable 100 %) | ≥ 0.8 |
| Grounding (LLM judge) | 96 % | 84–100 % across four runs | ≥ 0.95 |
| Coverage | 86 % | 72–98 % across four runs | ≥ 0.8 |

| Free checks | Result |
|---|---|
| GraphRAG vs plain hybrid RAG, retrieval only (14 offers) | 100 % vs 81 % status accuracy; 100 % vs 0 % on transferable skills |
| Prompt-injection set, heuristics (35 cases) | recall 86 %, no false positives; the three misses (two English paraphrases without trigger words, the one German attack) still reach the model only as data inside `<untrusted_offer>` |
| Model matrix, `matching` (6 cases) | 0.8B model 96 % vs 2B 92 %, half the median latency (p95 32.7 s vs 42.2 s) |

The Claude path is wired, capability-checked and unit-tested; the Claude numbers are one command away once a key has
credit: `uv run python evals/run_evals.py --profile cheap --judge-model anthropic:claude-opus-5-5 --max-cost 3`.
