# Changelog

Stages follow `docs/spec.md` §12. Decisions that go beyond the spec are in `docs/DECISIONS.md`.

## Stage 0 — skeleton
- uv project (Python 3.12), pinned dependencies (`pyproject.toml` ranges + exact `uv.lock`).
- Directory layout from spec §9, `app/config.py` (pydantic-settings), `CLAUDE.md`, `.env.example`.
- ruff (lint + format), mypy strict for `app/`, `kg/`, `mcp_servers/`, pytest with asyncio.
- `docker compose up postgres` → PostgreSQL 16 + pgvector on `127.0.0.1:5433`.

## Stage 1 — schemas and migrations
- `app/models/schemas.py`: domain models (`OfferSpec`, `Evidence`, `MatchReport`, `Draft`, `Review`,
  `UsageRecord`, `Application`) and LLM-facing models (`MatchAssessment`, `ReviewAssessment`,
  `SupervisorDecision`) kept free of JSON-schema keywords that structured-output modes reject; ranges are
  clamped by validators. Deterministic `compute_overall_score`.
- SQL migrations: documents/chunks (pgvector + generated `tsvector`), knowledge graph tables with
  provenance enforced by `CHECK (cardinality(evidence_chunk_ids) > 0)`, extraction cache, runs + event log,
  application tracker with de-duplication by offer fingerprint.
- `app/db.py`: shared async pool (pgvector registered) and an advisory-locked migration runner;
  `scripts/migrate.py`.
- Tests: schema rules, scoring, migrations idempotency, vector + full-text round trip, provenance check.

## Stage 2 — provider-agnostic model layer
- `config/models.yaml`: providers (Anthropic, OpenAI, Google, OpenRouter via OpenAI protocol, Ollama, fake),
  catalog with capabilities and current Claude 5.5 prices (incl. cache read/write), nine tasks, embeddings,
  profiles `cheap` / `quality` / `local` (`all_tasks` overlay, no cloud fallbacks offline).
- `app/llm/config.py`: Pydantic-validated config; layering tasks → profile → `MODEL__<TASK>` → request
  overrides; override syntax `provider:model|fallback:model`; glob catalog entries (`ollama:*`).
- `app/llm/capabilities.py`: `requires ⊆ caps` for model *and* fallbacks, unknown models/providers/tasks are
  errors, missing keys are warnings.
- `app/llm/registry.py`: the only place clients are built (`init_chat_model`; OpenRouter through the OpenAI
  client + `base_url`); `get_model`, `get_runnable` (`.with_fallbacks`), instance cache.
- `app/llm/structured.py`: `get_structured` (native structured output or JSON mode, one repair round),
  `get_text`, `get_tool_caller`; explicit fallback over 429/5xx/timeouts/refusals/missing keys/bad output;
  every paid attempt becomes a `UsageRecord`.
- `app/llm/provider_features.py`: Anthropic `json_schema` structured output (Claude 5.5 rejects forced
  tool choice), prompt-caching markers for long system prompts, capability-gated `temperature`/`effort`.
- `app/llm/usage.py`: cost incl. cache tokens, per-run USD budget, `llm_called` events, JSON logs.
- `GET /models`: effective task → model mapping (what is actually sent) + validation issues.
- 30+ unit tests on fake models (no keys); verified live against a local Ollama model.

## Stage 3 — mcp-offers
- `mcp_servers/offers`: FastMCP server with `fetch_offer(url)` and `parse_offer(html, url?)`.
- Fetching is defensive: http(s) only, no credentials in URLs, domain allowlist (`OFFERS_ALLOWED_DOMAINS`,
  subdomains included) re-checked on every redirect hop, hosts resolving to private/loopback/link-local
  addresses refused (SSRF), body streamed and capped at 2 MB, 15 s timeout, content-type check.
- Parsing: JSON-LD `JobPosting` (incl. `@graph`) → title, company, location, salary, employment type, skills,
  description; otherwise cleaned main text (selectolax/lexbor) without nav/header/footer/scripts; 40k-char cap.
- `mcp_servers/common.py`: shared CLI (`--transport stdio|http --host --port`) and JSON call logging.
- Tests with mocked HTTP (respx): allowlist, redirects, SSRF, size limits, timeout, content type, parsing.
  Verified against live justjoin.it pages (they carry JSON-LD).

## Stage 4 — ingest and hybrid RAG
- Demo candidate profile (`data/profile.example/`: CV, projects, skills, Polish preferences) and a skill
  taxonomy seed (`data/taxonomy/skills.yaml`, 68 skills: aliases, parents, case-sensitive words like "Go").
- `kg/chunking.py`: front matter, heading-scoped chunks (heading path kept), paragraph splitting, deterministic ids.
- `app/llm/embeddings.py`: `fastembed:` (multilingual MiniLM, 384 d) or `hash:<dim>` (offline tests/CI),
  selected in `models.yaml` or `EMBEDDINGS_MODEL`.
- `kg/ingest.py` + `scripts/ingest.py`: incremental (unchanged docs skipped, only changed chunks re-embedded,
  removed files deleted), automatic re-embedding when the embedding model changes.
- `kg/retrieval.py`: pgvector cosine + `tsvector` (prefix OR query, `simple` config for PL/EN) fused with RRF.
- `mcp_servers/profile_kb`: `search`, `list_documents`, `get_document`.
- Tests: chunking, taxonomy mentions/relations, RRF, ingest idempotency; "MCP server" returns the MCP project
  chunk (also verified with the real fastembed model, incl. a Polish query hitting the Polish chunk).

## Stage 5 — GraphRAG build
- `kg/schema.py`: extraction schema and allowed (source type, relation, target type) rules.
- `kg/extract.py`: `LLMExtractor` (task `kg_extraction`, prompt in `app/graph/prompts/`), augmented with every
  taxonomy skill the chunk mentions; `RuleExtractor` (no LLM) reading the profile's markdown conventions.
- `kg/resolve.py`: taxonomy canonicalisation (Skill/Technology as one group), punctuation-insensitive merge,
  embedding-similarity candidates adjudicated by task `entity_resolution` (cached), relation validation and
  de-duplication (weight = supporting chunks), derived SUBSKILL_OF/RELATED_TO from the taxonomy and from
  description similarity — each with the evidence of the two entities it connects.
- `kg/communities.py`: Louvain communities (networkx) with LLM (`community_summary`) or rule-based summaries,
  reused when membership is unchanged.
- `kg/build.py` + `scripts/build_graph.py --extractor auto|llm|rules`: per-chunk extraction cache keyed by content
  hash, atomic graph replacement; `auto` falls back to rules when no model is reachable.
- Tests: extractors, resolution (taxonomy, punctuation, LLM adjudication, distinct skills kept apart), provenance
  of every edge, incremental rebuild, LLM fallback.

## Stage 6 — GraphRAG retrieval
- `kg/graph_retrieval.py`:
  - `graph_search(skill, hops, k)`: taxonomy → entity mapping (alias, canonical, more specific child skills,
    name-embedding fallback); evidence paths via a recursive CTE that follows only evidence edges
    (USED_IN, DEMONSTRATES, PART_OF, HAD_ROLE, WORKED_AT); `transferable` through taxonomy parent/children/
    siblings or embedding neighbours, with the virtual first hop shown in the path; chunk evidence fused with
    hybrid search by RRF; `match_type` direct / transferable / none and a one-line explanation.
  - `explain_path(from, to)`: shortest path (recursive CTE, any relation, either direction) with evidence.
  - `global_search(question)`: community summaries ranked by embedding similarity, with grounding chunk ids.
  - `canonicalize(names)`: offer skill names → canonical taxonomy names + whether the profile has them.
- `mcp-profile-kb` exposes all of the above plus `kb_stats`.
- `app/mcp_client.py`: `MCPToolGateway` with long-lived sessions (stdio or streamable HTTP), structured results,
  `tool_called` events, one reconnect on transport failure.
- Tests: LangGraph → transferable via LangChain with a path and evidence; k8s → direct; Cloud met by AWS;
  Qdrant → transferable via pgvector; Rust → none; explain_path; global search; a real stdio round trip.

## Stage 7 — mcp-tracker
- `mcp_servers/tracker`: `save_application`, `list_applications`, `get_application`, `update_status`.
- Saving the same offer again updates the entry (fingerprint = normalised URL without tracking parameters, or
  title + company for pasted offers) and never wipes stored fields with empty values; every status change and
  re-save is appended to `status_history`; notes accumulate.
- Integration tests: CRUD, de-duplication, history, invalid status, tool schemas.

## Stage 8 — LangGraph graph (fake LLM)
- `app/graph/state.py` (`OfferState`, run-scoped `GraphContext` via LangGraph `Runtime`), `builder.py`,
  `checkpoint.py` (serializer with an explicit allowlist of state classes).
- Nodes: `supervisor` (deterministic intake; LLM only for ambiguous text; owns the routing policy),
  `offer_analyst` (fetch/parse via MCP, `OfferSpec` extraction, skill canonicalisation, system-owned `source_url`),
  `profile_matcher` (per-requirement `graph_search`, bounded tool-calling research loop only for requirements without
  evidence, structured assessment with E-labels, evidence-citation guardrail, deterministic overall score),
  `writer` (tagged CV + message, offer language, revision-aware), `reviewer` (deterministic length/language/
  coverage/over-claim checks + LLM grounding review), `human_approval` (`interrupt`; approve with edits / reject /
  request changes with feedback, capped).
- Prompts in `app/graph/prompts/*.md` (per-provider variants supported); offers always wrapped as
  `<offer_document>` data.
- 13 graph tests without keys: URL happy path to interrupt and approval with edits, review loop cap, human
  revision, ambiguous input, fetch error, hybrid mode, research loop, budget stop, auto-approve.

## Stage 9 — real models and MCP tools
- `scripts/run_offer.py`: terminal runner (URL, file or stdin) with live events (nodes, tool calls, LLM calls with
  tokens and cost, fallbacks), match table with graph paths, review issues, draft, per-task cost; `--profile`,
  `--override task=provider:model`, `--retrieval graph|hybrid`, `--approve/--reject`, `--out result.json`.
- Golden set: six offers (EN/PL, strong fit to poor fit; incl. "Senior Agentic AI Engineer – Claude" in the style of
  Just Join IT) with expected requirements, statuses and unscored optional items.
- Verified live end to end on a local Ollama model with the real MCP servers over stdio: 8 LLM calls, review loop ran
  twice, run paused at `awaiting_approval` with usage filled. (Anthropic key available but without credit.)
- Fixes from that run: lenient skill-name resolution (`Model Context Protocol (MCP)`, `LLM evaluation practices`),
  assessment↔requirement matching tolerant to numbering/renaming, explanations list projects only, recruiter
  message explicitly first-person, empty "unsupported claims" ignored.

## Stage 10 — API, SSE, checkpointer, web UI
- `app/main.py`: lifespan = logging → model-config validation (invalid config stops startup) → migrations → pool →
  `AsyncPostgresSaver` (state classes allow-listed) → MCP gateway → graph → run manager (marks runs interrupted by a
  restart as failed-but-retryable).
- `app/api/runs.py`: background run driver with per-run USD budget across resumes; events (`node_started`,
  `node_finished`, `tool_called`, `llm_called` with tokens/cost, `llm_fallback`, `awaiting_approval`, `done`, `error`)
  sequenced, persisted to `run_events`, replayable (`?after=` / `Last-Event-ID`); outcome persisted before the
  terminal event is announced.
- `app/api/routes.py`: `POST /runs` (profile, per-task overrides, retrieval mode), `GET /runs`, `GET /runs/{id}`
  (state + cost per task/model), `GET /runs/{id}/events` (SSE), `POST /runs/{id}/resume` (approve with edits /
  reject / revise with feedback), `POST /runs/{id}/retry`, `GET /runs/{id}/cv.md`, `GET/PATCH /applications`,
  `GET /models`, `GET /health` (DB, MCP ping, model validity, knowledge-base stats, re-index warning),
  `POST/GET /admin/rebuild-graph` (Bearer `ADMIN_TOKEN`).
- `app/mcp_client.py`: each MCP session owned by its own task (anyio enter/exit rule), reconnect by signal.
- Web UI (`app/api/static/`, no build step, DOM-only rendering — no HTML strings): pipeline stepper with time and cost
  per step, live activity log, offer facts, match score ring + requirement table (status chips, score bars, graph
  paths, evidence on click), editable CV with live preview, message with 120-word counter, approve / request changes /
  reject, CV download, history, application tracker with status changes, per-task model overrides, health pill.
- E2E tests over HTTP with real Postgres and real MCP servers (fake LLM): full approve flow, revise then reject,
  errors, health, admin auth, static assets.

## Stage 12 — production packaging
- `Dockerfile`: one slim image (uv, locked deps, non-root, healthcheck) for API, MCP servers and bootstrap.
- `docker-compose.yml`: `postgres` → `bootstrap` (migrations + ingest + knowledge graph; `--extractor auto` falls back to
  rules without a key) → `mcp-offers`, `mcp-profile-kb`, `mcp-tracker` (streamable HTTP, healthchecks) → `api` on
  127.0.0.1:8000; `--profile local` adds Ollama; real profile mounted read-only from `./data/profile`.
  Verified: full stack up, API ↔ MCP over HTTP, health ok, key-less run fails gracefully.
- CI (`.github/workflows/ci.yml`): ruff + format check + mypy strict → unit + integration tests against a pgvector
  service (real MCP servers over stdio, fake LLM) → Docker build. `evals.yml`: manual golden-set evals with real
  models, results uploaded as artifacts.
- Structured logging fix found in compose: extra fields that clash with `LogRecord` attributes (`args`, `message`)
  crashed INFO logging; `safe_extra()` prefixes them.
- `POST /runs` refuses a run whose tasks have no usable credentials (422 with what to set or which profile to pick)
  instead of failing mid-run.

## Stage 11 — evaluations
- `evals/common.py`: golden loader (with unscored `optional` items), in-process runner on the real stack
  (`auto_approve=False`, nothing written to the tracker), metrics (extraction P/R/F1 after taxonomy canonicalisation,
  status accuracy incl. transferable, LLM-judge grounding with a claim cap, deterministic coverage, cost, p50/p95),
  results JSON and a regenerated `evals/report.md` with caveats.
- `evals/run_evals.py` (`--judge-model` to grade with a different, stronger model; exits non-zero below thresholds),
  `evals/rag_ablation.py` (`--mode retrieval`: free, no LLM; `--mode pipeline`: full runs with `search` vs
  `search + graph_search`), `evals/model_matrix.py` (stops before the writer for extraction/matching).
- Results so far (local 2B model for every task, incl. the judge — Claude runs pending API credit):
  - golden set: extraction F1 0.93 ✅, status accuracy 92 % ✅ (transferable 100 %), coverage 95 % ✅,
    grounding 86 % ⚠️ (judge-limited: the 2B judge flags true claims and twice returned malformed JSON);
  - retrieval-only ablation: GraphRAG 100 % vs plain hybrid RAG 85 % status accuracy; transferable 100 % vs 0 %;
  - full-pipeline ablation: plain RAG falls to 50 % / 29 % on the offers that hinge on transferable skills,
    GraphRAG stays at 100 % there.

---

# v3 (spec v3.1, `docs/spec.md`)

## v3 · stages 0/3 — `agentkit`, `retrieval`, versioned prompts (refactor, no behaviour change)
- `agentkit/` is a standalone package (a test forbids imports of `app`, `kg`, `retrieval`, `mcp_servers`):
  `llm/` (router, structured output, usage; `UsageRecord` now in `agentkit.llm.records`, re-exported by
  `app.models.schemas`), `tracing/` (events + JSON logging, trace-id aware), `mcp/` (tool gateway),
  `context/isolation.py`, `prompts.py`, `settings.py` (env-based; the app registers its own settings and its task list).
- `retrieval/`: chunking, ingest and hybrid search moved out of `kg/` (which is GraphRAG only now).
- Prompt library: `prompts/<name>/v1.md` with front matter (version, task, author, target model, changelog),
  active versions in `config/prompts.yaml`, provider variants `v1.<provider>.md`; every `UsageRecord` lists the
  prompt versions it was produced with (`prompts: ["matching@v1"]`).
- Offer text is wrapped in `<untrusted_offer>`; closing/opening tags inside the content are neutralised.
- `models.yaml`: `context_budget_tokens` per task, `guardrail_check` task, `fast` profile, `vllm` and `azure`
  (Foundry, OpenAI v1 endpoint) providers; providers may declare `api_key_optional`.
- Checkpoints written before the move still load (serializer allows both module paths).

## v3 · stage 1 — Agentic SDLC
- `docs/constitution.md` is the single source of project rules; `scripts/gen_agent_rules.py` generates
  `CLAUDE.md`, `AGENTS.md` and `.github/copilot-instructions.md` (CI fails if they are stale: `--check`).
- Spec-Driven Development: `specs/000-template/` (requirements with Given/When/Then, design, tasks),
  `scripts/new_spec.py` (`"<title>" [--section 9.4]`, `--adr "<title>"`); MADR ADRs `docs/adr/0001–0015`
  record the v3 decisions (agentkit split, prompt library, Langfuse, Pydantic AI, guardrails, GraphQL, Next.js, …).
- Claude Code: skills `new-spec`, `write-adr`, `add-mcp-tool`, `add-llm-task`, `run-evals`; subagents
  `spec-reviewer`, `test-writer`, `reviewer`, `security-reviewer`, `eval-analyst`; commands `/implement-task`,
  `/review-pr`, `/eval-diff`; hooks (after a `.py` edit: `ruff format` + the related unit tests; before
  `git commit`: secret scan of the staged diff; prompt/model change: eval-gate reminder); `.mcp.json` exposes
  the project's `profile_kb` and `tracker` MCP servers to coding agents.
- DevSecOps in CI: `security` job (bandit, pip-audit on the locked dependencies, gitleaks over history,
  trivy filesystem/IaC scan, SBOM with syft), trivy scan of the built image; AI review workflow
  (`claude-code-action`, skipped without `ANTHROPIC_API_KEY`); PR template with the spec/ADR/eval checklist.
- `runs._set` only updates allow-listed columns (bandit B608 is skipped in config with that justification).

## v3 · stage 2 — audit log and v3 schema (`specs/001-audit-log-and-v3-schema`)
- Migration `004_v3.sql`: `audit_log` — append-only by trigger (no `UPDATE`; `DELETE` only through
  `prune_audit_log(keep_days)`), no content in rows (ids, statuses, counts, field names); `uploads`;
  `chunks.chunk_strategy`; `runs.mode` (`full`/`quick`), `runs.file_ref`, `runs.trace_id`; run statuses
  `awaiting_triage` and `stopped`.
- `app/audit.py`: `AuditEntry` refuses long strings and nested/oversized details (content cannot leak into the trail).
- Tracker writes its audit row in the same transaction as the change (`application.created|updated|status_changed`);
  MCP tools take `actor` (`user` from the API, `agent` by default).
- Runs: `run.created`, `run.decision` (action, edited fields, feedback length), `run.retried`; `GET /audit`.
- `app/retention.py`: `delete_run` (row + events + LangGraph checkpoints, leaves a `run.deleted` row) and
  `sweep_runs(days)` (finished runs only); the endpoints come with the API stage.

## v3 · stage 4 — tracing (`specs/002-tracing`, ADR 0008)
- `agentkit/tracing/tracer.py`: OpenTelemetry spans run → node → tool / LLM generation with Langfuse and GenAI
  attributes (model, usage incl. cache tokens, cost, prompt name/version, session, tags). Exporters selected by
  env: `langfuse` (OTLP to `/api/public/otel`), `otlp` (any backend), `console`, `none`.
- One trace per drive of a run (start / resume / retry), grouped by `session.id = run_id`; `runs.trace_id`,
  `trace_id` + `trace_url` in `GET /runs/{id}` and `llm_called`; logs carry the active `trace_id`.
- W3C trace context travels to MCP servers in the request `_meta`; server spans join the caller's trace.
- Human decisions become Langfuse scores (`human_decision`, `approved`) on the trace that produced the draft.
- `deploy/observability/langfuse.compose.yml` (self-hosted Langfuse with headless init) and a Jaeger service in
  the `observability` compose profile; checked by hand: a full API run lands in Langfuse 4.94 as one trace
  with 26 observations including MCP-server spans, and in Jaeger over OTLP.
- New dependencies: `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` (no Langfuse SDK).

## v3 · stage 5 — documents, chunking strategies, retrievers (`specs/003-documents-and-chunking`)
- Profile documents can be PDF (text layer, `pypdf`) and DOCX (`python-docx`; headings, lists and tables
  become Markdown) next to Markdown and plain text. Formats are sniffed from the bytes; size, page-count and
  DOCX expansion limits; unusable files are reported by ingest (`errors`) and keep their previous chunks.
  docling can be preferred via `config/retrieval.yaml: parsers.prefer` (ADR 0006).
- `config/retrieval.yaml`: chunking strategy `markdown_headers` | `fixed` | `semantic`, sizes, search and
  rerank settings. Each chunk records its strategy; a strategy change re-chunks everything; `/health` reports
  `reindex_needed` when the index was built with another embedding model or strategy.
- `evals/chunking_experiment.py` (16 labelled queries, no LLM): default chunk size lowered from 1500 to 800
  characters — MRR@5 0.75 → 0.91 with less context per query (`docs/reports/chunking.md`). Results go to
  `evals/report.md`.
- `retrieval/retriever.py`: `Retriever` protocol, `PgHybridRetriever` with optional fastembed cross-encoder
  rerank (falls back to the fused order on failure); `retrieval/blobs.py`: content-addressed local blob store
  for uploads.
- New dependencies: `pypdf`, `python-docx`.

## v3 · stage 9 — context budget, Pydantic AI offer analyst (`specs/004-context-and-pydantic-ai`, ADR 0011)
- `agentkit/context/budget.py`: token estimates, de-duplication, selection within `context_budget_tokens`,
  edge ordering (best evidence at the start and the end of the block). The matcher, writer and reviewer render
  evidence within their task budget, with the evidence the match report cites pinned; selections are visible
  on the node span (`context.evidence.*`).
- The offer analyst is a Pydantic AI agent: `TaskAgent("offer_extraction", OfferSpec)` with an output validator
  that sends ungrounded skills back to the model once and drops them if they persist; inverted salary ranges
  are fixed. Same router, fallbacks, budget and cost accounting as the LangGraph nodes.
- `agentkit.llm`: `TaskAgent`, `get_pydantic_ai_model(task)` (`FallbackModel` over the task's candidates),
  `build_pydantic_ai_model` (Anthropic, OpenAI protocol, Ollama; fake → `FunctionModel`), usage from token counts.
- Checked live on Ollama (qwen3.5:2b, `local` profile): extraction of a golden offer in 13 s. Ollama's OpenAI
  endpoint ignores Pydantic AI's `thinking` setting, so thinking is turned off with `reasoning_effort: none`.
- New dependency: `pydantic-ai-slim[anthropic,openai]`.

## v3 · stage 10 — guardrails, prompt-injection eval, eval gate (`specs/005-guardrails-and-eval-gate`, ADR 0007)
- `app/guardrails/` + `config/guardrails.yaml`: offer size limit; prompt-injection heuristics (EN/PL rules,
  role markers, prompt exfiltration, score manipulation; invisible characters removed, Unicode tag text decoded,
  look-alikes folded with NFKC) on the page text and job-board skills together, with a `guardrail_check` model
  second opinion on flagged sentences only (fails safe; may clear only borderline scores, never override / role
  marker / hidden-text hits), then neutralise (cut to the end of the paragraph) / block / flag; supervisor input
  wrapped as untrusted too.
- PII pseudonymisation at the model layer (`agentkit.context.redaction` + `Pseudonymizer`): emails, phones,
  PESEL, IBAN/NRB and profile links become placeholders for providers outside `skip_providers` and are restored
  in results (tool-call arguments replayed in tool loops included); a recruiter's contact data — wherever it
  shows up in a node's prompt — comes back only for analysis tasks and is `[contact removed]` in the candidate's
  documents. Optional Presidio engine adds person names (preloaded at startup, fails loudly if not installed).
- Reviewer: contact details that are not the candidate's own are a `privacy` blocker (masked in the message).
- `GuardrailEvent` in state, `guardrail_triggered` SSE events, span events.
- `evals/injection/cases.yaml` (35 cases: 22 attacks incl. 3 deliberate paraphrase / German misses and
  soft-hyphen / bidi / full-width variants, 13 hard negatives) + `evals/injection_eval.py`. Heuristics: recall
  0.86, FPR 0, payload left after neutralising 0/17. Pipeline on the `local` profile (qwen3.5:2b): the model
  confirmed all 19 flagged cases, attack success 0/22 (the 3 heuristic misses held by isolation), benign offers
  altered 0/13.
- Eval gate: `evals/gate.py` compares the newest comparable results with `evals/baseline/*.json`
  (injection heuristics and pipeline, chunking on hash embeddings, golden set on the default profile — full set,
  no failed cases) and writes the table to the job summary; `.github/workflows/eval-gate.yml` runs it on PRs that
  touch prompts, config, the graph, guardrails, agentkit, retrieval, KG or evals (golden set only with a key),
  with results in a fresh directory (`EVAL_RESULTS_DIR`) so committed files cannot stand in for them.
- Found by the pre-commit review and fixed before this commit: neutralising left the sentence after the trigger,
  job-board skills skipped screening, recruiter contacts were restored into drafts outside `<untrusted_offer>`,
  replayed tool calls carried raw PII, soft hyphens / bidi isolates / full-width letters dodged the rules.

## v3 · stage 8 — offer documents over MCP, legacy ATS adapter, MCP standards (`specs/006-mcp-documents-and-legacy-ats`, ADR 0016)
- `offers.parse_document(html | file_ref)`: uploaded offer files (PDF, DOCX, MD, TXT, saved HTML) are resolved
  through the `uploads` table and the blob store and parsed by the document parsers; `parse_offer` stays as a
  deprecated alias until v4. The graph accepts `file_ref` (`input_kind: file`; the API exposes it in stage 11);
  the analyst reads files only through MCP.
- New server `mcp-legacy-ats`: `find_candidate_status(offer_ref)` (SOAP, retry with backoff + circuit breaker,
  falls back to the last export with `live=false`, `as_of` and a warning) and `import_export_csv(path)`
  (idempotent by file hash and row hash, older rows never win, rejected rows reported with line and reason,
  audited). Anti-corruption layer for legacy codes, Polish dates, cp1250; `defusedxml`; export paths confined;
  local or SFTP export source (asyncssh). Migration `005_legacy_ats.sql`.
- Compose profile `legacy`: SOAP mock (WSDL + 2 operations, `LEGACY_MOCK_FAIL_EVERY` for outages), `atmoz/sftp` with
  the sample export, `mcp-legacy-ats` on `127.0.0.1:8104`; `.mcp.json` registers it for Claude Code.
- MCP over HTTP: shared bearer token (`MCP_AUTH_TOKEN`, sent by the API, 401 otherwise) and a Host allow-list
  (`MCP_ALLOWED_HOSTS`, 421 otherwise) that keeps DNS-rebinding protection on in compose; servers run under uvicorn.
- `docs/mcp-standards.md`: tool catalogue, naming, schemas, errors, untrusted content, idempotency, limits,
  resilience, transports and auth, versioning, tests. DECISIONS 38–40.
- Hardening after review: linear HTML sniffing of uploads (the old regex backtracked exponentially on leading
  comments), undated export rows never overwrite dated statuses, concurrent imports of one file report instead of
  failing, SFTP paths confined after the server resolves symlinks, SOAP fault text and long CSV values kept out of
  agent-facing messages, HTTP MCP servers refuse to start without `MCP_AUTH_TOKEN` beyond loopback.
- Verified against a real `atmoz/sftp` container (symlinks out of the export directory refused, login and host-key
  problems reported as configuration errors) and a real FastMCP server over HTTP (token, allowed and refused
  hosts).

## v3 · stage 11, part 1 — API access, uploads, data lifecycle (`specs/007-api-access-uploads-and-data-lifecycle`)
- `app/services/` (runs, uploads, applications, profile, retention) with domain errors turned into
  `{"detail": ...}` responses in one place; REST routes split by area (`app/api/routes/`). GraphQL will call the
  same services.
- Access: API keys (`API_KEYS=id:key,...`, `Authorization: Bearer` or `X-API-Key`, constant-time compare) or, with
  no keys, *local mode* — only `LOCAL_NETWORKS` clients that address the API as a `LOCAL_HOSTS` name (DNS-rebinding
  protection). The caller (`key:<id>` / `local`) is recorded in audit rows (`details.principal`), tracker changes
  included. `/healthz`, the UI shell and the OpenAPI docs stay public; `/admin/*` keeps `ADMIN_TOKEN`.
- Rate limits per caller and minute, reads and writes separately (429 + `Retry-After`); Redis/Valkey when
  `REDIS_URL` is set (fails open), memory otherwise.
- `POST /uploads`: PDF, DOCX, MD, TXT, saved HTML; content must match the type; de-duplicated by SHA-256; size
  checked from `Content-Length` before the body is read (413 / 411). `POST /runs {file_ref}` analyses the file
  (through mcp-offers), the run list shows its name.
- `DELETE /runs/{id}` (events, checkpoints, unused offer file; one `run.deleted` audit row), retention sweep
  (`RETENTION_DAYS`, `AUDIT_RETENTION_DAYS`, every `RETENTION_SWEEP_HOURS`, or `POST /admin/retention`).
- Profile in the app: `GET/POST /profile/documents`, `DELETE /profile/documents/{id}`, `DELETE /profile`
  (files, chunks, embeddings, graph rows, extraction cache), re-index progress at `GET /profile/rebuild`
  (single flight, one pending pass); `POST /admin/rebuild-index` (old `/admin/rebuild-graph` kept, deprecated).
- Compose: `uploads` volume shared by the API and mcp-offers, profile folder writable by the API only, Valkey for
  rate limits. `.env.example` documents the new settings. DECISIONS 41–46.
- Security review fixes before commit: cross-site changes refused in local mode (`Origin` / `Sec-Fetch-Site`; a page
  could post a multipart form to 127.0.0.1), local mode ends behind a proxy (`X-Forwarded-*`, `Forwarded`, `Via`),
  body limits enforced before authentication for every request (counted bytes, not only `Content-Length`),
  failed API-key and admin-token attempts limited per address, `ADMIN_TOKEN` ≥ 16 characters, profile re-index
  uses the free rules extractor with a per-pass cost ceiling (`MAX_COST_PER_REBUILD_USD`), profile parsing off the
  event loop, conditional run deletion and resume (multi-replica safe), profile file names hashed in audit rows,
  Valkey on an internal network and only the compose gateway trusted. DECISIONS 41–49.
- Compose network now has a fixed subnet (compose recreates the network on the next `up`).
- Fixed: guardrail events were dropped when a run's checkpoint was read back (`GuardrailEvent` missing from the
  serializer allow-list; a test now walks the state types). `POST /admin/rebuild-index` answers "running" at once.

## v3 · stage 11, part 2 — quick check, estimates, metrics (`specs/008-quick-check-estimates-and-metrics`, ADR 0012)
- Quick check: `POST /runs {mode: "quick"}` analyses and matches, then pauses (`awaiting_triage` event and status)
  with the score, strengths, gaps and missing requirements; `resume {action: "draft"}` continues the same run to
  the writer (nothing analysed twice), `{action: "stop"}` ends it (`stopped`). New graph node `triage`; actions
  that do not fit the pause → 409 naming the right ones; decisions audited.
- `POST /runs/estimate`: expected cost (low / expected / high) and duration per task for a mode, model profile and
  overrides — the median of recent finished runs once there are three, `config/cost_model.yaml` priors before;
  flags estimates above `MAX_COST_PER_RUN_USD`.
- `GET /metrics/summary?days=N`: runs by status, cost per run, time to first event and to the first decision
  point, per task × model calls / cost / latency p50-p95 / fallback rate, node latency against budgets, reviewer
  failure rate, guardrail hits per run; SLO targets (`config/slo.yaml`) with met / not met / no data, firing
  alerts (`config/alerts.yaml`), latest result of each evaluation kind. A node over its latency budget logs a
  warning. The three config files are validated at start-up, together with the rest of the configuration
  (cost-model tasks exist in `config/models.yaml`, latency budgets name real graph nodes).
- `POST /runs/estimate` validates the profile and overrides exactly like `POST /runs` (one shared check).
- Bundled UI: a **Quick check** button next to Analyze, and the triage decision (write the application / skip) in
  the banner when a quick run pauses.

## v3 · stage 11, part 3 — latency: live draft, caches, parallel matching (`specs/009-latency-streaming-cache-parallel-matching`, ADR 0013, 0014)
- **Live draft:** the writer streams (`TextTask.ainvoke(..., on_delta)`), and the API sends `draft_delta`
  `{revision, attempt, text}` over SSE while the model writes. Live-only: no id, not stored, not replayed.
  Pseudonymisation placeholders are restored before text leaves the server (text is released at whitespace, so a
  placeholder is never split); a fallback after a mid-stream failure starts `attempt + 1`. The bundled UI fills the
  draft editor as it arrives.
- **Usage with streaming:** openai-protocol providers are asked for usage in streams (`stream_usage`); a stream
  without counts is charged an estimate (`UsageRecord.estimated`), never zero.
- **Per-provider concurrency:** `providers.<name>.max_concurrency` in `config/models.yaml` (Ollama 2, hosted 8);
  waiting for a slot counts neither against a call's timeout nor its latency.
- **Parallel matching:** offers with more than `MATCHING_BATCH_SIZE` (12) requirements are assessed in parallel
  batches (each with its own requirements and evidence, plus what the research loop found) and merged into one
  report; shorter offers keep one call.
- **Caches (`agentkit.cache`, Redis / memory / none):** `mcp-profile-kb` caches `search`, `graph_search` and
  `global_search` under an index version (migration 006: `kb_state`, bumped by a trigger on every write to the
  profile and graph tables) and drops older entries when it moves; query embeddings are cached in process;
  `mcp-offers` caches fetched pages per URL and fetch policy for an hour and keeps its HTTP connections alive.
  Tool logs say `cache: hit|miss`. New settings: `CACHE_BACKEND`, `PROFILE_CACHE_TTL_S`, `OFFER_CACHE_TTL_S`,
  `MATCHING_BATCH_SIZE`.
- **Review fixes:** a deleted profile leaves the cache within seconds (version watcher, results computed across a
  change are dropped, failed Redis clears retried); memory caches are bounded by size and sweep expired entries;
  pages over 256 KB are not cached and the offers client keeps no cookies; a failed matching batch cancels the
  others, each batch may cite only evidence it was shown and sees everything research found; the run budget is
  checked again after waiting for a provider slot; a removed contact is reported once; migration 007 takes the
  index-version lock before row locks; the UI never approves a partially streamed draft.

## v3 · stage 11, part 4 — GraphQL (`specs/010-graphql`, ADR 0010)
- **`/graphql` (Strawberry):** `run(id)`, `runs(limit)`, `applications(status)`, `application(id)`; nested offer,
  match (requirements with their evidence and graph paths), draft, review and usage, each value the REST value
  (contract test against `GET /runs/{id}`). Run details in lists load through DataLoaders (one batch per query).
- **Mutations** `startRun`, `resumeRun`, `updateApplicationStatus` use the REST request models and services: same
  validation messages, same audit rows with the caller. Errors carry `extensions.code`; unexpected ones are masked.
- **Subscription** `runEvents(id, after)` over `graphql-transport-ws`: the SSE events (live `draft_delta` with
  `seq: null`), complete when the run comes to rest.
- **Access and limits:** the REST access check for HTTP and WebSocket (key in headers or `connection_init`); a
  request is one read, each mutation one write; local mode refuses cross-site WebSocket handshakes. Depth 10,
  15 aliases, 2 000 tokens, no mutations over GET, `GRAPHQL_INTROSPECTION`, GraphiQL only in local mode.
- **After the security and constitution reviews:**
  - The WebSocket carries subscriptions only (queries there escaped the read limit and kept DataLoader caches for
    the connection's lifetime, so a deleted run stayed readable); each subscription costs one read. Queries and
    mutations are `POST` only (a cross-site `<img>` could spend the read budget with a GET); a subscription over
    HTTP is a readable 400.
  - DataLoaders are fresh for every operation; every 10 run details cost one more read; detail loads share four
    slots in the process (the database pool also serves running graphs); one failing run fails only its own
    `detail`.
  - Caller mistakes before execution (a variable of the wrong type) are answered as they are and never logged
    (graphql-core quotes the value, which may be offer text); only request-model validation maps to
    `INVALID_INPUT`, a validation error inside a service is masked and logged.
  - Security headers on every response (`X-Frame-Options: DENY`, `frame-ancestors 'none'`, `nosniff`,
    `Referrer-Policy`): GraphiQL cannot be framed with a mutation filled in. Introspection defaults to off with
    API keys; `connection_init` within 5 s; WebSocket frames up to 1 MiB in the image; only string
    `Authorization` / `X-API-Key` values are read, the first of repeated headers wins.

## v3 · stage 12 — Next.js web UI (`specs/011-next-js-frontend`, ADR 0009)
- **`web/`:** Next.js (App Router) + TypeScript strict, built as a static export that the API serves at `/`
  (`WEB_DIR`; without a build the bundled page stays). `pnpm dev` proxies the API paths to `API_ORIGIN`.
- **Typed client:** `scripts/export_openapi.py` writes `web/openapi.json`, `openapi-typescript` generates
  `src/api/schema.d.ts`, `openapi-fetch` calls it; both have a `--check` in CI. Errors show the API's own sentence.
- **Pages:** new run (URL / text / file, quick check or full application, model profile, per-task overrides, live
  estimate, hints for what is missing); run (timeline with time and cost per step, running cost, activity log,
  match with evidence and graph paths, the draft while it is written, editor with live preview, approve with edits /
  request changes / reject, triage, copy / download / print the CV, title and notification when a decision waits);
  history; tracker; profile (documents, upload, delete, re-index progress); dashboard (metrics, SLOs, alerts, evals).
- **Events** over `fetch` streaming (so the API key header can be sent), resumed after the last `seq` with backoff;
  the stored draft replaces the streamed one before approval is possible.
- **Access:** on a 401 the UI asks for a key once (one dialog for concurrent calls), keeps it in this browser only.
- **Safety and accessibility:** offer text and model output render as text (Markdown without HTML or images, links
  only `http(s)`, `rel="noopener noreferrer nofollow"`); status as icon + word + colour; skip link, visible focus,
  labelled controls, live regions, reduced motion; an axe check (WCAG 2.2 AA tags) of every page finds no serious or
  critical violations (it found one: the CV preview is now a focusable region).
- **Tests:** Vitest for the client, the event parser, the run reducer and formatting; Playwright against the real app
  on fake models (`scripts/e2e_server.py`, database `copilot_e2e`): paste → approve with an edit → tracker, quick
  check → write, axe on every page.
- **Delivery:** a `node:24` stage in the `Dockerfile` builds the export into the image; CI job `web` (lint, types,
  unit, API types, build, Playwright with Postgres) and `export_openapi.py --check` in `lint`.
- **After review** (code and security reviews):
  - Local mode checks every `X-Forwarded-Host` as well as `Host`: the dev proxy rewrites `Host` to the API's own, so
    a page on another site could reach a local API through `pnpm dev`; the dev server now listens on 127.0.0.1 only.
  - Every page gets a Content-Security-Policy with the sha256 of each inline script it shipped with
    (`app/api/web.py`); `connect-src 'self'`. Playwright fails a test on any CSP report or uncaught error.
  - A miss under an API path is the API's JSON 404, not the UI's 404 page; the export is chosen once at start-up, so
    `/` and the other pages never disagree.
  - Events: a replayed `awaiting_*` frame no longer ends a resumed stream early; the run page ignores late
    answers from an older refresh and from an unmounted page; the live draft shows only while the writer runs.
  - Copy falls back to selecting the text when the clipboard is refused; printing shows the CV alone.
  - `scripts/e2e_server.py` drops only a local database ending in `_e2e` (`--force` for another host) and unsets
    provider keys, tracing and Redis settings before it starts.
  - CI: read-only token by default, third-party actions pinned to a commit (Dependabot proposes bumps); the image's
    web export is root-owned; `.dockerignore` excludes `.env` files at any depth.
  - `tests/integration/test_ui_contract.py` reads `web/src/lib/types.ts` and checks that the API sends every field
    the UI declares; `Markdown.test.tsx` checks that HTML, script links and images never render.

## v3 · stage 13 — evals at scale, cost model, load tests, runbooks (`specs/012-evals-at-scale-cost-model-load-tests-and-runbooks`)
- **Golden set of 14 offers:** the v1 offers plus one synthetic counterpart of each target offer in `docs/spec.md`
  §11 (`style_of`, one case each). `run_evals.py --private` runs only your real offers from
  `evals/golden/private/` (git-ignored, labelled against your real profile, results in `evals/results/private/`,
  never a baseline, never in `evals/report.md`).
- **Eval gate:** `evals/baseline/golden.json` requires all 14 cases; a PR runs the three-case smoke subset on the
  `cheap` profile against `golden-smoke.json`.
- **First 14-case run** (local profile, a 2B model for every task, judge included; `evals/report.md`): extraction
  F1 0.82, below the 0.85 threshold because two synthetic offers got no requirements extracted at all (the other
  eleven average 0.97); status accuracy 81 %, grounding 96 %, coverage 86 %; one case timed out in review. The
  cloud profiles are measured by the nightly workflow with a key.
- **Nightly evals** (`.github/workflows/evals.yml`, also by hand): the keyless evaluations (retrieval ablation,
  injection heuristics, chunking) always; the full golden set on real models only with the `ANTHROPIC_API_KEY`
  secret (a visible warning without it), with a spend cap and the `cheap` profile on a scheduled run, as a report
  that does not fail the night; a k6 load smoke. Results are artifacts; CI never commits them.
- **Cost model:** `scripts/cost_model.py` prices measured usage (the newest full golden result, preferring a cloud
  profile; or the `llm_called` events with their cache tokens; or the priors, named as such) for every model
  profile, with prompt caching and against a self-hosted GPU (GPU-seconds per run, GPUs for a volume, break-even).
  `--write` refreshes the tables in [`docs/cost-model.md`](docs/cost-model.md).
- **Fake provider latency:** `latency_s` waits without blocking the event loop on every path (plain, streamed,
  structured, Pydantic AI); `max_calls` bounds the call log for a long-running server.
- **Load tests:** `scripts/e2e_server.py --load` serves the real API behind a key on fake models with a set latency;
  `loadtest/` holds k6 scenarios (parallel runs to approval and resume, GraphQL reads, SSE replays) with the SLO
  thresholds, run from a digest-pinned `grafana/k6` image. [`docs/reports/load-test.md`](docs/reports/load-test.md):
  the 8 model slots bind first (about 0.8 runs/s at 2 s a call, every SLO holds); with them lifted one process was
  CPU-bound in mcp 1.30 checking each tool's output schema against the metaschema on every call.
  `agentkit/mcp/validation.py` backports mcp 2's compiled-validator cache (parity-tested against the SDK):
  11.7 → 15.6 runs/s. Finding F1: run one API replica per database until live events fan out across replicas.
- **Runbooks** ([`docs/runbooks/`](docs/runbooks/README.md)): a slow run, provider errors, MCP errors, a backlog of
  runs, from the symptom to the signal and the fix; `tests/unit/test_runbooks.py` checks that every named alert,
  metric, event, log line, config key, setting, API field and task key still exists.
- **After review** (code and security reviews):
  - The load server turns admin endpoints off; the throw-away database guard refuses `hostaddr=` / `service=`,
    drops `PGHOST`, `PGHOSTADDR`, `PGSERVICE`, `PGSERVICEFILE` and checks that libpq reached this machine before
    `DROP`; `REDIS_URL`, `CACHE_BACKEND` and `MODEL_PROFILE` are pinned so a `.env` cannot bring shared Redis back.
  - k6 runs without the usage report; `run.sh` deletes a summary and fails if the API key shows up in it. Every
    scenario also needs over 99 % of checks to pass (a GraphQL error comes back with HTTP 200).
  - Runbook commands keep the key and the database password off command lines.
  - The cost model skips a golden result that recorded no usage instead of pricing every profile at $0.
  - Nightly: checkouts keep no credentials; a missed golden threshold shows on the step without stopping the
    optional pipeline ablation.

## v3 · stage 14 — security and governance docs (`specs/013-security-and-governance-docs`, ADR 0017)
- **Documents tied to the code:** [`docs/security/owasp-llm.md`](docs/security/owasp-llm.md) (the 2025 OWASP Top 10
  for LLM Applications: how each risk shows up here, the mechanisms, the tests, the residual risk),
  [`docs/governance/risk-register.md`](docs/governance/risk-register.md) (R1–R14, each with owner, mitigation, test
  or residual), [`docs/governance/data-retention.md`](docs/governance/data-retention.md) (every store, how long,
  how it is deleted and the test that proves it; the audit catalogue),
  [`docs/governance/model-card.md`](docs/governance/model-card.md) (task → model per profile, generated by
  `scripts/model_card.py`; who sees what data; evaluation results) and
  [`docs/governance/ai-act-assessment.md`](docs/governance/ai-act-assessment.md) (verified against the current text
  and dates; ADR 0017 keeps the tool candidate-only so Annex III point 4 does not apply).
- **References are checked:** the documents cite `` `test: …` ``, `` `code: …` ``, `` `config: …` ``,
  `` `setting: …` ``, `` `table: …` ``, `` `audit: …` ``, `` `result: …` `` and `` `doc: …` ``;
  `tests/unit/doc_refs.py` resolves each one (a test must exist, run in CI and not skip itself; a code name must be
  defined, not imported; a result must be committed), and `tests/unit/test_governance_docs.py` fails on a broken or
  malformed reference, a table without a retention row, or an audited action the catalogue does not list.
- **Pseudonymisation outside a run:** the knowledge-graph build and the evaluation judge call models inside
  `pii_scope()`, the scope graph nodes use; a nested scope joins the active one.
- **AI note:** every draft, in the web UI and the bundled UI, says a model wrote it, which models the run used and
  that the candidate is the author; while it streams it names no models.
- **After review** (code and security reviews):
  - Requirement names from an offer are one line, at most 80 characters, without angle brackets, and escaped where a
    prompt lists them outside the `<untrusted_offer>` block. The matcher's research loop answers every tool call, at
    most three a step, records refusals and tells the model nothing about a transport error.
  - MCP tools turn an unexpected exception into "`<server>.<tool>` failed"; logs and traces keep an exception's type
    and its message cut to 300 characters (traces without the stack); the in-memory rate limiter forgets client
    addresses when the minute ends.
  - Checkouts keep no credentials; `.dockerignore` keeps out everything `.gitignore` keeps out as private data.
  - The API key test needs no provider key (the unit and integration suites run keyless).
  - Second review: what a model wrote after reading the offer (the matcher's rationales, the reviewer's remarks, a
    previous draft) reaches later prompts with its markup escaped; requirement names must be printable single-spaced
    text. The process log gets tool arguments by size only; uvicorn's loggers go through the same JSON formatter; a
    model fallback's error is cut to 300 characters; Redis rate-limit counters expire a second after their minute.
    The reference check no longer lets a placeholder hide a reference or a comment stand for a TypeScript name.

## v3 · stage 15 — Helm, kind, Terraform, deploy to staging (`specs/014-kubernetes-and-terraform`, ADR 0018)
- **Probes and transport:** `GET /readyz` (no key; 200 when the database answers within `READYZ_TIMEOUT_S`, the
  image's `HEALTHCHECK` uses it). The MCP servers run stateless over streamable HTTP and the API opens a connection
  per call, so MCP replicas scale and roll without breaking a run.
- **Helm chart** (`deploy/helm/offer-copilot`):
  - The API is a singleton (finding F1: the chart refuses a second replica) and rolls out with `Recreate`.
  - The MCP servers each get an HPA (2–4) and a PDB; Valkey keeps nothing on disk; Postgres runs on kind only.
  - Pods run non-root on read-only roots with all capabilities dropped; images are pinned by digest.
  - Ingress is denied by default, with an allow rule per path the app uses. Secrets come only from an existing
    Secret or External Secrets (Secret Manager through Workload Identity).
  - `config/*.yaml` is synced into the chart; a config change rolls the pods.
  - The API's init container runs the migrations, a post-install/upgrade hook re-indexes the profile through the
    API, and an optional nightly CronJob runs the golden smoke set on its own database with a spend cap.
  - The GKE Ingress has a managed certificate and a one-hour backend timeout for streams.
  - Custom resources are validated against vendored schemas (`deploy/helm/schemas/`).
- **kind:** `make k8s-up` creates the cluster, builds and loads the image (tagged by content), and generates the
  Secret into git-ignored files, never printed. It then installs the chart and runs the smoke test: health, MCP,
  knowledge base, and the network policy actually dropping a stray pod's connection.
- **Terraform** (`deploy/terraform/gcp`):
  - GKE Autopilot with private nodes, its control plane reached through the DNS endpoint.
  - Cloud SQL Postgres 16 with a private IP, TLS, PITR and pgaudit.
  - Secret Manager secrets without values, Artifact Registry with immutable tags, and two private buckets.
  - Cloud Armor and a TLS policy, and Data Access audit logs.
  - A Google identity per workload, and GitHub Workload Identity Federation for the deployer.
  - `terraform test` plans it against mock providers. checkov and trivy scan it, and every skip carries a reason.
- **Deploy workflow** (`.github/workflows/deploy.yml`): chart, Terraform and policy-scan jobs on every pull request
  and push; kind on pull requests that change what the cluster runs. On `main`, a keyless staging deploy:
  - It builds the image with the embedding model baked in and scans it, then authenticates and pushes it.
  - It runs `helm upgrade --install --rollback-on-failure`. Without the GCP variables, a warning instead.
- **Docs:** [`docs/deploy.md`](docs/deploy.md) (kind, values, secrets and identities, the first GKE deploy step by
  step, rolling back, F1, egress, forward-only migrations, residual risks, troubleshooting) and ADR 0018.
- **After review** (code and security reviews):
  - Identities: four service accounts without API tokens. Only the API and mcp-offers have Google identities.
    External Secrets authenticates as an account no pod uses. Each bucket is granted only to whoever reads it.
  - Egress policies for every pod that needs no internet. Database connections check the certificate against
    the instance's own CA.
    The evals job gets its own Postgres user, which cannot open the user's database. Its spend cap must be a plain
    number between 0 and 20.
  - The deployer may impersonate only from `deploy.yml` on `main`, started by a push. On the project it may only
    connect to the cluster; in the cluster, a namespaced Role covers what the chart renders on GKE, with no Secrets
    and no volume claims. An admission policy refuses any pod running as the secrets identity. Helm keeps its
    records in ConfigMaps.
  - The staging job builds and scans before it authenticates, so the auth action's credentials file never reaches
    the build context (also kept out by `.dockerignore`). ci.yml runs trivy from the digest-pinned image.
  - `make` recipes stop at the first failing command (GNU Make 3.81 ignores `.SHELLFLAGS`).
  - `/readyz` answers concurrent probes with one query, reused for `READYZ_CACHE_S`.
  - The smoke test requires status `ok` and a timed-out connection. The index job keeps waiting when a failed pass
    has another one pending.

## v3 · stage 16 — Azure adapters (`specs/015-azure-adapters`, ADR 0019)
- **One image, four switches.** Each Azure backend is turned on by its own setting and checked at start-up, which
  names a missing endpoint or the missing `azure` extra. With every switch off nothing changes and no Azure SDK is
  imported. Postgres stays the system of record.
- **Models:** the `azure` provider calls Microsoft Foundry through the OpenAI v1 endpoint, with an API key or
  Microsoft Entra ID (a bearer-token provider, no key). The catalog has three Foundry deployments and an `azure`
  profile with no fallback outside the tenant. `MODEL_PROVIDERS=azure` makes start-up, request overrides and the
  router refuse every other provider. Prompts to this provider skip pseudonymisation, because the data stays in
  the tenant.
- **Uploads:** `AzureBlobStore` keeps uploaded offers in a Blob Storage container behind the `BlobStore` protocol
  (content-addressed names, retention sweep included). An outage answers 503 with `Retry-After`.
- **Parsing:** `AzureDocumentIntelligenceParser` (`prebuilt-layout`, Markdown) joins the parser chain
  (`DOCUMENT_PARSERS`). Its output is normalised to plain Markdown with pipe tables. A failing service passes the
  file to the next parser, and with `builtin` first only scans are sent. Uploads in `mcp-offers` and the profile
  ingest use the same chain.
- **Search:** `AzureAISearchRetriever` runs one hybrid query and reads every hit back from Postgres, so a stale or
  altered index entry never reaches a prompt. When the service fails or times out, Postgres answers. Every ingest
  syncs the index as a copy of `chunks`: batches of at most 1000, stale keys deleted, one sync at a time. A failed
  sync shows as `behind` in `/health` and is retried by the next ingest or the sweep. `POST /admin/rebuild-index`
  resyncs.
- **Contract tests:** the local and Azure implementations of each protocol pass the same tests, on SDK fakes built
  from the SDKs' own models. Each adapter also has a `live` test (`tests/live/test_azure_live.py`) that skips when
  its settings are missing.
- **Packaging and AKS:**
  - The `azure` extra, built in with `--build-arg EXTRAS=azure` or compose `EXTRAS=azure`.
  - The `values-azure.yaml` overlay: Workload Identity labels only on the pods that call Azure, a service account
    per identity, and the Key Vault SecretStore.
  - Backend settings derived from the `azure.*` values, so the pods cannot disagree.
  - HTTPS egress for `mcp-profile-kb` while search is on.
- **Docs:** [`docs/azure.md`](docs/azure.md) (what goes where, resources, a role per identity, settings, AKS, costs,
  retention, troubleshooting), ADR 0019, the Azure stores in `docs/governance/data-retention.md`, and DECISIONS
  69–80.
- **After review** (code and security reviews):
  - The `azure` provider has no default endpoint. A missing or non-Azure `AZURE_AI_ENDPOINT` is refused before any
    call; without the check, the OpenAI client would have used `api.openai.com`.
  - `AZURE_TOKEN_CREDENTIALS` names one credential per pod, so no pod reaches the node's identity through IMDS. The
    evals job keeps the local backends and uses the `azure` profile with a key.
  - The chart requires `AZURE_SEARCH_INDEX`. An index with other fields is never deleted, and chunk text is not
    retrievable from the index.
  - Migration 009 adds a chunks version, so a graph build no longer shows the index as behind.
  - When the index returns chunks Postgres lacks, Postgres answers.
  - The sync lock has a deadline, the sync has a timeout, and a connection that cannot release the lock is closed.
  - Parsing:
    - Tags are stripped completely.
    - Whitespace cleanup is linear: 200k blanks took 33 s and now take milliseconds.
    - A refused credential is no longer called transient.
    - Switching parsers re-chunks the files.
    - `mcp-offers` reuses a parsed upload for an hour.
  - Blob errors are narrowed to the service and the network. The retrieval settings read the repository's `.env`.
    CI audits the `azure` extra and scans the Azure image.
- **After a second security review** (of those fixes; no blocker):
  - The evals job's key moved to `evals.providerKeys`. The chart refuses `AZURE_AI_API_KEY` among the API's keys
    while the API has a workload identity, because the key would silently win over it.
  - The SDK check works in an image without any Azure package.
  - Search falls back to Postgres when the index answers short while it is behind.
  - The parsed-upload cache drops expired entries on every use, and keeps nothing reached through a transient
    fallback.

## v3 · stage 17 — agentic SDLC metrics and presales materials (`specs/016-agentic-sdlc-metrics-and-presales-materials`, ADR 0020)

- **Metrics from the repository** (`scripts/sdlc_metrics.py` → [`docs/reports/sdlc-metrics.md`](docs/reports/sdlc-metrics.md)):
  - From the history: commits and the agent-assisted share (`Co-Authored-By`), test lines against code lines per
    UTC ISO week.
  - Per spec: status, tasks, and lead time from the first commit to the one that ticked the last task. Specs are
    read from `HEAD`; a merge that brings in the last tick counts.
  - Review findings from `Review-Accepted` / `Review-Rejected` trailers on review-fix commits: "not recorded" is
    never shown as zero.
  - The eval trend per baseline check, using the gate's own result selection and verdicts.
  - On request: merged pull requests from GitHub GraphQL (`--github`: lead time, the share an AI reviewer looked
    at, its threads addressed or open) and LLM cost from Postgres (`--from-db`: per week, and per finished run by
    profile and mode next to the cost model's estimate).
  - Every source is named with the reason it was or was not used, and the command still exits 0. The same inputs
    give the same bytes. The token and the database URL never reach the output.
- **`agentkit/sdlc`**: the generic part (git, specs, GitHub, the report), with no application imports and mypy
  strict, usable in any repository that follows the conventions.
- **Way of working:**
  - [`docs/agentic-sdlc.md`](docs/agentic-sdlc.md) covers the loop, roles, commit conventions and what each number
    can and cannot say.
  - [`docs/ai-engineering-standards.md`](docs/ai-engineering-standards.md) covers when agent output is accepted, the
    paths that always need a person (each one checked to exist), prompts, review findings and the hardening
    checklists.
  - The spec template's review task asks for the trailers. The constitution names the metrics command.
- **Presales** ([`docs/presales/`](docs/presales/)):
  - A discovery template: process, data, integrations, legal limits including residency and the Azure tenant,
    success metrics and the token budget, each question with why it matters for the design.
  - A two-hour architecture workshop.
  - An eleven-minute demo in seven steps, each with what to show and say, the command or page, and a fallback
    without a model key or Langfuse. The demo runs on the fictional example profile.
- **Blueprints** ([`docs/blueprints/`](docs/blueprints/README.md)): the model layer, MCP-only data access, the eval
  gate and the agentic SDLC kit. Each covers problem, shape, where it lives here, reuse, tests, and pitfalls
  numbered from DECISIONS.
- **Checked documents:** `tests/unit/doc_refs.py` resolves `cmd:` (scripts and their options, including option
  values with written-out choices; `-m` modules found without importing them; make targets; compose files,
  profiles and services; pnpm scripts), `route:` (the OpenAPI document and the UI's pages) and `dir:`. An inline
  command or route outside a checked reference fails the document test.
- **Docs:** ADR 0020 and DECISIONS 81–83 (review trailers in the last paragraph, the done commit, cost by profile).
  Specs 007–010 are marked implemented, so the report no longer flags their status.
- **After review** (constitution and security reviews; 23 findings accepted, 1 rejected, recorded in the commit's
  trailers):
  - Lead time:
    - A merge is diffed against its first parent.
    - "Same commit" compares commits, not seconds.
    - The first commit is the oldest by date.
  - The gate's documentation describes its real rule: `min`/`max` bounds and a tolerance for `--update`. There is
    no five-point drop rule.
  - GitHub input is checked:
    - Only GitHub's own error types are echoed.
    - Odd bodies, malformed tokens and non-slug values make the section unavailable instead of crashing or
      widening the search.
    - origin must be on github.com itself.
  - `--from-db` opens a read-only session with connect and statement timeouts.
  - A bad `--repo`, an empty `--ai-pattern` or a `--github` value that is not owner/repo exits 2.
  - A broken `--mode` value in the standards was found by the new option-value check and fixed.

## v3 · wrap-up

- **README** rewritten for v3:
  - Architecture with the CLI, the quick-check triage, Azure Foundry, the legacy ATS adapter and tracing.
  - The reusable `agentkit/` package.
  - Observability.
  - The injection guardrail and pseudonymisation.
  - All the evaluations.
  - How it is built (spec-first, the constitution, `.claude/`, the SDLC metrics, blueprints, presales).
  - A status that separates what ran live from what is only checked offline. An independent fact-check against
    the repository found 16 inaccuracies, all fixed.
- **The `run-evals` skill** named a gate option that does not exist (`--update-baseline`); it is `--update`.
- **Gates at the end of v3**, all green:
  - ruff, ruff format, mypy strict;
  - the generated rule files, the OpenAPI document and the model card are up to date;
  - 1 237 tests (unit, integration on Postgres, chart, Terraform; 8 `live` tests need keys);
  - web: lint, typecheck, 43 unit tests, API types, build;
  - the keyless evaluations (injection heuristics, chunking) pass the eval gate.

  The golden set and the live tests were not run: no model key with credit.

## v3 · after the merge
- **CI on `main` was red** after v3 was merged: its first run on the v3 commits.
  - The secret scan flagged four made-up values in tests. They are waived one by one in `.gitleaksignore`
    (commit, file, rule, line), so any other finding still fails (DECISIONS 84).
  - `test_run_is_one_trace_per_drive` read the exported spans as soon as the event stream ended, but the run's
    root span closes only after the run has flushed its event writes. A slow database on CI made the gap
    visible. The test now waits for the run to finish; a 0.3 s delay added locally at that point made the old
    test fail and the new one pass.
- **Three more CI failures came to light** once the first ones were fixed (a failed step hides the later ones):
  - The image scan found CVE-2026-115905 (CRITICAL) in the `zip` crate inside the `uv` binary copied into the
    image. uv is now mounted for the two install steps only (`RUN --mount=from=uv`), so the image runs without it.
  - The image scan also took sample service-account objects in the Anthropic SDK's docstrings for keys. They are
    waived for that package's files only (`deploy/trivyignore-image.yaml`, DECISIONS 85).
  - The CI tree scan flagged the GKE control plane for having no authorized networks, which
    `deploy/.trivyignore` already accepts (there is no IP endpoint). The scan now reads that file.
  - `make helm-check` failed on the Azure overlay with the evals job on: the overlay leaves the job's key out of
    the vault sync, and the chart refuses the job without it. The check now syncs the key for that overlay, as the
    chart tests already did (`AZURE_EVALS_KEYS`).
- The repository is public. Before the switch: a secret scan of the whole history, commit emails (all GitHub
  noreply) and the tracked data (only the made-up example profile).
