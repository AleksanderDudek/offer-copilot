# Spec v3.1 update — implementation plan

> **For agentic workers:** this is a multi-subsystem roadmap. Each phase below is implemented from its own
> `specs/NNN-<name>/{requirements,design,tasks}.md` (Spec-Driven Development, spec §13.1), test-first, and
> ends with green gates + a CHANGELOG entry + a commit. Steps inside `tasks.md` use checkbox syntax.

**Goal:** bring the working v1 system (spec v1 stages 0–12, 124 green tests) to spec v3.1 (`docs/spec.md`):
reusable `agentkit`, Agentic SDLC tooling, tracing, document parsers, context engineering, Pydantic AI,
guardrails, versioned prompts, eval-gate, legacy integration, richer API (auth, uploads, quick check,
GraphQL, Redis), Next.js UI, governance docs, Kubernetes/Terraform, Azure adapters, presales material.

**Architecture:** keep the v1 core (LangGraph graph, MCP-only data access, provider-agnostic router, GraphRAG
in Postgres) and grow around it. Move the reusable layers (model router, MCP gateway, tracing, context,
prompt library, eval toolkit, cache, resilience) into `agentkit/` with no dependency on `app/`; move document
handling (chunking, parsers, retrievers, blob stores, ingest) into `retrieval/`; leave `kg/` = GraphRAG.

**Tech stack additions:** pydantic-ai-slim 2.x, langfuse 5.x + OpenTelemetry SDK, strawberry-graphql, redis,
pypdf, python-docx, asyncssh, defusedxml; optional extras: `docling`, `azure` (azure-search-documents,
azure-ai-documentintelligence, azure-storage-blob, azure-identity), `presidio`. Frontend: Next.js + TypeScript,
openapi-typescript, Playwright. Infra: Helm, kind, Terraform (GCP), validated through Docker images.

**Working rules:** branch `spec-v3`; no pushes; commit per phase; `uv run ruff check . && uv run ruff format
--check . && uv run mypy agentkit app kg retrieval mcp_servers && uv run pytest` green before each commit;
check installed library source in `.venv` (or Context7) before using any new API.

---

## Constraints found during analysis

- No model API keys on this machine (and none in CI): every new feature must be testable on the `fake`
  provider; live checks use the local Ollama (`qwen3.5:2b`). Claude-based eval numbers stay "pending credit".
- `helm`, `kind`, `terraform`, `k6` are not installed: validate charts/IaC/load tests with Docker images
  (`alpine/helm`, `hashicorp/terraform`, `grafana/k6`, `kindest/node` + a kind binary in the scratchpad).
- `data/profile/` is empty: the demo profile in `data/profile.example/` is the reference for golden sets.
- Langfuse self-host (v3 architecture: Postgres + ClickHouse + Redis + MinIO) is heavy; the compose profile
  `observability` provides it, tests use an in-memory OTel exporter.

## Decisions (become ADRs in `docs/adr/`)

| # | Decision | Why |
|---|---|---|
| 0001 | Agents reach data/network only through MCP (`ToolGateway`) | v1 rule, now an ADR |
| 0002 | One model router per task; provider-specific code only in `provider_features.py` + factory | v1 rule; Pydantic AI models are built by the same factory |
| 0003 | Postgres for vectors, full text, the graph and checkpoints | one service, transactions, small graph |
| 0004 | Provenance is a DB constraint | v1 |
| 0005 | `agentkit/` is a standalone package (no `app.*` imports), configured by env/explicit calls | reuse in other projects (spec §15) |
| 0006 | Document parsers: built-in light parsers (markdown, pypdf, python-docx) by default; docling and Azure Document Intelligence as optional extras behind `DocumentParser` | docling pulls PyTorch; uploads must work out of the box |
| 0007 | PII: reversible regex pseudonymisation by default (placeholders restored in the output), Presidio optional | the CV must still contain the candidate's contact data; no 500 MB NLP model by default |
| 0008 | Tracing through a `Tracer` interface; Langfuse (OTel-based SDK) and plain OTLP exporters; trace context into MCP via `_meta.traceparent` | vendor-neutral, one trace end to end |
| 0009 | Next.js static export served by FastAPI | one origin, one image, no Node server in production |
| 0010 | REST for the UI and simple clients, GraphQL for integrations needing nested reads; both over `app/services` | spec §9.2 |
| 0011 | Pydantic AI for `offer_extraction`: typed output + output validator with `ModelRetry` (grounding of extracted skills in the offer text) | spec §5.4; validators are where Pydantic AI adds value |
| 0012 | Quick-check mode = an extra `triage` interrupt after matching, in the same run/thread | no re-analysis when the user decides to write the application |
| 0013 | Matching assessment fans out in parallel batches inside the node (bounded per-provider concurrency), not with `Send` | same latency gain, no per-batch checkpoints, simpler tests |
| 0014 | Cache: `Cache` protocol (Redis / memory / null) used server-side in MCP servers; keys include the index version | spec §10.1; invalidation by construction |
| 0015 | Golden set: synthetic offers "in the style of" the named ones; real ones in a git-ignored folder | no copied job ads in the repo |

## File structure (target)

```
agentkit/                     standalone, mypy strict
  llm/        config, registry (+get_pydantic_ai_model), capabilities, structured (+streaming), usage,
              provider_features, embeddings, fake, pydantic_ai (usage/fallback glue), concurrency
  mcp/        gateway (MCPToolGateway, ToolGateway, ToolCallError), tracing propagation helpers
  tracing/    events (emit/bind_emitter/node_scope), tracer (Tracer, NoopTracer), otel, langfuse, logging
  context/    tokens (estimate), budget (ContextBudget), selection (dedupe, rerank, edge ordering, trim)
  evals/      metrics (P/R/F1, accuracy, percentiles), gate (compare vs baseline), judge helpers
  prompts.py  PromptLibrary (frontmatter, versions, provider variants, usage recording)
  cache.py    Cache protocol, RedisCache, MemoryCache, NullCache
  resilience.py  retry with backoff, CircuitBreaker
retrieval/                    chunking (strategies), parsers, blob stores, retrievers (Pg, Azure), ingest
kg/                           GraphRAG only (extract, resolve, communities, build, graph_retrieval, repository, taxonomy, schema)
prompts/<name>/v1.md          + config/prompts.yaml
app/
  api/ (routes split: runs, profile, applications, admin, metrics, uploads), graphql/, services/,
  guardrails/ (injection, pii, output), graph/ (+ nodes/triage.py), auth.py, ratelimit.py
mcp_servers/legacy_ats/       + deploy/legacy/ (SOAP mock, SFTP seed)
web/                          Next.js app (static export → app/api/static/ui at build time)
deploy/helm, deploy/kind, deploy/terraform/gcp
docs/{constitution,adr/,security/,governance/,runbooks/,reports/,presales/,blueprints/,...}
specs/000-template, specs/0NN-*
.claude/{agents,skills,commands,hooks}, .claude/settings.json, .mcp.json, AGENTS.md, .github/copilot-instructions.md
```

## Phases (in execution order)

Each phase: write `specs/NNN-*/` → tests first → implementation → gates → CHANGELOG (“v3 stage N”) → commit.

### P0 — spec v3.1 + this plan (v3 stage 0, docs part)
- [x] `docs/spec.md` = v3.1, v1 archived; plan saved. Commit.

### P1 — `agentkit` + `retrieval` + prompt library (v3 stages 0/3, refactor without behaviour change)
- [x] Move `app/llm/*` → `agentkit/llm/*`; `UsageRecord` → `agentkit/llm/usage.py` (re-exported by `app.models.schemas`).
- [x] Move `app/observability.py` → `agentkit/tracing/events.py` + `agentkit/tracing/logging.py`.
- [x] Move gateway part of `app/mcp_client.py` → `agentkit/mcp/gateway.py`; `app/mcp_client.py` keeps server registry + `connections_from_settings`.
- [x] `agentkit/settings.py` (env: `MODELS_CONFIG_PATH`, `MODEL_PROFILE`, `EMBEDDINGS_MODEL`, `FASTEMBED_CACHE_DIR`); no `app.*` imports in `agentkit` (test enforces it with an import-graph check).
- [x] Move `kg/chunking.py`, `kg/ingest.py`, `kg/retrieval.py` → `retrieval/`.
- [x] Prompt library: `prompts/<name>/v1.md` with front matter; `config/prompts.yaml`; `agentkit/prompts.py`; usage records carry `prompts` (name@version); offer block renamed to `<untrusted_offer>` with closing-tag neutralisation.
- [x] `context_budget_tokens`, `azure`/`vllm` providers, `guardrail_check` task in `models.yaml`.
- [x] Gates green (same 124 tests, imports updated) + new tests for prompt library and agentkit isolation.

### P2 — Agentic SDLC (v3 stage 1)
- [x] `docs/constitution.md` → `scripts/gen_agent_rules.py` generates `CLAUDE.md`, `AGENTS.md`, `.github/copilot-instructions.md`; `--check` in CI.
- [x] `specs/000-template/`, `docs/adr/0000-template.md` (MADR) + ADRs 0001–0015.
- [x] `.claude/skills/{new-spec,add-mcp-tool,add-llm-task,run-evals,write-adr}/SKILL.md`; agents `spec-reviewer`, `security-reviewer`, `eval-analyst` (+ existing); commands `implement-task`, `review-pr`, `eval-diff`; hooks (format + related tests after Python edits, secret scan before `git commit`, eval-gate reminder after prompt edits) in `.claude/settings.json`; `.mcp.json`.
- [x] CI: DevSecOps job (bandit, pip-audit, gitleaks, trivy fs/config, SBOM via syft), agent-rules check, PR template, AI review workflow (claude-code-action, only when the secret exists).

### P3 — audit log + schemas (v3 stage 2)
- [x] Migration `004`: `audit_log`, `uploads`, `chunks.chunk_strategy`, `runs.mode`, retention helpers. Tracker writes audit rows; API records human decisions.

### P4 — tracing (v3 stage 4)
- [x] `Tracer` interface; spans for run → node → tool / LLM generation (tokens, cost, prompt versions, tags); Langfuse + OTLP exporters selected by env; `trace_url` in `llm_called` and `GET /runs/{id}`; W3C context into MCP calls; compose profile `observability` (Langfuse self-host). Tests with in-memory exporter.

### P5 — documents + chunking + retrievers (v3 stage 5)
- [x] `DocumentParser` (markdown, text, pdf, docx; docling/azure optional), `BlobStore` (local; azure optional), `Retriever` (pg; azure optional), chunking strategies `markdown_headers` | `fixed` | `semantic` from `config/retrieval.yaml`, strategy recorded per chunk, `/health` reindex warning; optional cross-encoder rerank; `evals/chunking_experiment.py`.

### P6 — context engineering + Pydantic AI + guardrails + eval-gate (v3 stages 9–10)
- [x] `agentkit/context` (token estimate, budget, dedupe, edge ordering) applied where evidence is rendered.
- [x] `get_pydantic_ai_model(task)` in the registry (same candidates, caps, fallbacks, usage/cost); offer_analyst runs a Pydantic AI agent with an output validator; fake provider through `FunctionModel`.
- [x] `app/guardrails/`: injection heuristics (+ `guardrail_check` for flagged input), PII pseudonymisation round trip, output contact-data check; `GuardrailEvent` in state; `guardrail_triggered` events; `config/guardrails.yaml`.
- [x] Injection set `evals/injection/*.yaml` + `evals/injection_eval.py` (deterministic mode in CI, model mode with keys).
- [x] Eval-gate: `evals/gate.py` (results vs `evals/baseline/*.json`), `.github/workflows/eval-gate.yml`.

### P7 — MCP (v3 stage 8)
- [x] `parse_document` (html | file_ref; `parse_offer` alias), uploads readable by mcp-offers through the blob store.
- [x] `mcp-legacy-ats`: SOAP mock (WSDL + two operations) and SFTP export (compose profile `legacy`), anti-corruption layer, idempotent CSV import, retry + circuit breaker; `docs/mcp-standards.md`.

### P8 — API + UX backend (v3 stage 11)
- [x] `app/services/` (runs, uploads, applications, profile, retention; metrics → spec 008); routes split by area. (spec 007)
- [x] Auth (`Authenticator`: API keys / local-only), rate limiting (Redis or memory), upload limits. (spec 007)
- [x] `/uploads`, `file_ref` runs, `/profile/documents` CRUD + rebuild progress, `DELETE /profile`, `DELETE /runs/{id}`, retention sweep (spec 007); quick-check mode + `triage` node + `draft`/`stop` actions, `/runs/estimate`, `/metrics/summary` + SLO/alerts (spec 008).
- [x] `draft_delta` streaming (ephemeral events) (spec 009).
- [x] Redis cache in mcp-profile-kb and mcp-offers; parallel batched matching with per-provider concurrency (spec 009).
- [x] GraphQL (Strawberry) (spec 010): queries, mutations, `runEvents` subscription, DataLoaders, depth limit; contract tests REST ≡ GraphQL.

### P9 — Next.js frontend (v3 stage 12)
- [x] `web/` app: new run (URL/text/file, quick/full, profile + estimate, overrides), run view (timeline, match, live draft, editor, approval/triage), history, tracker, profile, dashboard; OpenAPI client; a11y; print view.
- [x] Static export into the image (multi-stage Dockerfile); Playwright e2e against the API on the fake provider. (spec 011)

### P10 — evals, load, ops docs (v3 stage 13)
- [x] Golden set + 9 synthetic offers; `scripts/cost_model.py` + `docs/cost-model.md`; k6 scenarios + `docs/reports/load-test.md`; `docs/runbooks/*`; `config/slo.yaml`; re-run retrieval ablation; nightly workflow. (spec 012)

### P11 — security & governance docs (v3 stage 14)
- [x] `docs/security/owasp-llm.md` (risk → mechanism → test), `docs/governance/{model-card,risk-register,ai-act-assessment,data-retention}.md` (AI Act status verified on the web).

### P12 — Kubernetes + Terraform (v3 stage 15)
- Note from the load test (`docs/reports/load-test.md`, finding F1): the API runs one replica per database (no HPA on it) until live events fan out across replicas and runs have an owner with a heartbeat.
- [x] Helm chart (api, mcp-*, redis optional, ConfigMaps, Secret refs, HPA, PDB, probes, NetworkPolicy, Jobs/CronJobs), kind config + `Makefile` (`k8s-up`), Terraform GCP module (GKE Autopilot, Cloud SQL + pgvector, Secret Manager, Artifact Registry); CI: helm lint, terraform validate, tflint/checkov, image push + staging deploy (guarded by secrets). (spec 014; Valkey instead of Redis, staging guarded by repository variables since it needs no secret)

### P13 — Azure adapters (v3 stage 16)
- [x] `azure` provider (Foundry OpenAI v1 endpoint), `AzureAISearchRetriever`, `AzureDocumentIntelligenceParser`, `AzureBlobStore`; shared contract tests (Pg vs Azure with SDK fakes). (spec 015; Entra ID besides keys, `MODEL_PROVIDERS` to keep prompts in the tenant, AKS overlay with Workload Identity and Key Vault, `docs/azure.md`, ADR 0019)

### P14 — SDLC metrics + presales (v3 stage 17)
- [x] `scripts/sdlc_metrics.py` + `docs/reports/sdlc-metrics.md`; `docs/{agentic-sdlc,ai-engineering-standards}.md`; `docs/presales/*`; `docs/blueprints/*`. (spec 016; generic part in `agentkit.sdlc`, review trailers in the spec template, `cmd:`/`route:`/`dir:` references checked, ADR 0020)

### P15 — wrap-up
- [x] README rewrite (EN), full gates, independent review (subagent), fixes, final CHANGELOG. (README fact-checked against the repository, 16 fixes; Python, web and keyless eval gates green)

## Self-review

- Spec coverage: every v3.1 stage 0–17 maps to a phase; stage 18 (stretch) intentionally out of scope.
- Risk: P1 touches every import; done first, with no behaviour change, so later phases build on a stable base.
- Unverifiable here: Claude quality numbers (no key), real Langfuse Cloud, real GKE/Azure — covered by local
  substitutes (Ollama, self-hosted Langfuse / in-memory exporter, kind, SDK fakes) and documented as such.
