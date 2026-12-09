# 015 — Azure adapters: tasks

Starts after spec 014 is complete (stage 15 green and committed). One task at a time: test first, then code, then
tick the box and commit. Azure SDK fakes live in `tests/azure_fakes.py`: they implement only the calls the adapters
make, use the SDKs' own model classes, and return the documented response shapes. "Extra absent" is an import
blocker on `azure` (`sys.meta_path`), since the dev group installs the SDKs.

- [x] **T1** — the `azure` extra (and the same packages in the dev group), `retrieval/azure/{__init__,settings,common}.py`
  (`AzureSettings` from env and `.env`, `require_sdk`, `credential_for(key, aio=…)`), `retrieval/backends.py`
  (`validate_backends`, `BackendConfigError`) called from the API lifespan, `mcp_servers.common.run()` and
  `scripts/ingest.py`, the `azure` loggers at WARNING, the repo-wide import rule · AC15, AC16 (credentials) ·
  tests: `tests/unit/test_architecture.py` (`azure` imported only in `retrieval/azure/*` and inside
  `provider_features.py`), `tests/unit/test_azure_common.py` (blocked SDK → message names `uv sync --extra azure`;
  key → `AzureKeyCredential`, none → sync or aio `DefaultAzureCredential`; keys are `SecretStr` and absent from
  `repr`; default settings validate with the SDK blocked and load no `azure` module, in a fresh interpreter that
  imports the API app and every MCP server; the auth-mode log line holds no key; `azure` loggers at WARNING)
- [x] **T2** — models: `ProviderConfig.entra_scope` and `has_credentials`, `provider_features.entra_token_providers`,
  registry wiring for LangChain and Pydantic AI, `MODEL_PROVIDERS`, catalog entries and the `azure` profile with
  dated prices, chart config synced · AC1, AC2, AC3, AC4 · test: `tests/unit/test_azure_models.py` (respx on
  `<endpoint>chat/completions`: key → `Authorization: Bearer <key>`, no `api-version`, body with the deployment,
  `max_completion_tokens`, no `temperature`; `get_structured` parses and records usage and cost; a Pydantic AI agent
  the same; no key → bearer from a fake credential, scope `https://ai.azure.com/.default`, provider called per
  request; `validate_models` and `/health` accept the Entra-only profile; blocked SDK → message; token absent from
  caplog and usage records; profile tasks resolve within `azure`, judge ≠ writing, no `temperature` capability,
  dated price comment; `MODEL_PROVIDERS=azure` → 422 for an `anthropic` override, start-up error for a default
  configuration on `anthropic`), `tests/unit/test_sync_chart_config.py` (chart copy equal) · then `run-evals`,
  eval-gate green
- [x] **T3** — Blob Storage: `blob_key_from_uri`, `BlobUnavailableError`, `AzureBlobStore`, `make_blob_store`,
  `BLOB_STORE`, wiring in `app/main.py` and `mcp-offers` (closed on shutdown), 503 mapping, a sweep that survives a
  failed or foreign delete · AC5, AC6 · tests: `tests/unit/test_blob_contract.py` (one suite parametrised over local
  and Azure-with-fake: URI form, dedup, round trip, unknown key, `..` segment / leading `/` / backslash refused,
  `CV..final.pdf` accepted, delete twice, foreign-scheme delete → False + warning; Azure writes only the configured
  container with `overwrite=True`; service error → `BlobUnavailableError` without the service text),
  `tests/unit/test_azure_common.py` (`BLOB_STORE=azure` without account URL or container → `BackendConfigError`
  naming it, from the API settings and from `mcp-offers`' run), `tests/integration/test_offer_uploads.py` (upload
  through the API with the Azure store on the fake is read back by `parse_document(file_ref=…)`; a failing fake →
  503 and a retryable tool error; the sweep goes on after a failed delete)
- [x] **T4** — Document Intelligence: `TryNextParser`, the next-parser dispatch in `parse_document`, pypdf's "no text
  layer" as `TryNextParser`, `AzureDocumentIntelligenceParser` with `_normalise`, the name in `ParserName` and
  `build_parsers`, `DOCUMENT_PARSERS` · AC7, AC8, AC9 · tests: `tests/unit/test_parser_contract.py` (built-ins and
  Azure-with-fake over the PDF/DOCX fixtures: non-empty Markdown without HTML tags, names, pages; the request's
  model id, Markdown output and page range; Markdown/text never reach Azure; `[builtin, azure]`: text-layer PDF →
  pypdf only, scanned PDF → Azure; `[azure, builtin]`: HTTP error, timeout and 429 → built-in, a warning without file
  name or text; every parser failing → `ParseError` naming the file and the next step, without the service text;
  missing endpoint → `BackendConfigError`), `tests/unit/test_offers.py` (an uploaded PDF parsed through
  `mcp-offers` uses the configured parsers)
- [x] **T5** — Azure AI Search retriever: `rerank_hits` shared with `PgHybridRetriever`, `AzureAISearchRetriever`
  (hybrid request, ids re-read with `get_chunks` in order, stale ids dropped, Postgres fallback on service errors),
  `retrieval.backend` + `RETRIEVAL_BACKEND`, `azure_ai_search.index` + `AZURE_SEARCH_INDEX`, `make_retriever`
  choosing, chart config synced · AC10, AC11, AC12, AC14 · tests: `tests/integration/test_retriever_contract.py`
  (one suite over Pg and Azure-with-fake on the same seeded chunks: ≤ k hits, provenance fields from Postgres,
  score order, the rare-term chunk first, reranker applied; the Azure request's text, vector field, k-nearest,
  escaped filter, select; an index id missing from Postgres dropped; an index text that differs → Postgres text;
  a failing fake → the Pg hits and a warning), `tests/unit/test_documents.py` (backend config and env override; the
  cache fingerprint changes with the backend), `tests/integration/test_mcp_cache.py` or a new profile-kb test
  (`ProfileKB` builds the Azure retriever; `graph_search` still reads Postgres) · then `rag_ablation` (pg) unchanged,
  eval-gate green
- [x] **T6** — index sync: migration 008, `AzureSearchIndex.ensure_index` and `sync` under an advisory lock,
  `ProfileRepository.mark_search_synced`, the ingest hook, `IngestReport.search_index`, `/health` `search_index`,
  the retention sweep's retry · AC13 · tests: `tests/integration/test_azure_index_sync.py` (fake clients over a
  seeded Postgres: the index definition (key, filterable fields, vector dimensions from the probe, HNSW cosine);
  a dimension change recreates the index; 2500 chunks → batches of 1000/1000/500; stale keys deleted; a deleted
  document's chunks leave the index; version bumped and recorded as synced; a failing upload → `search_index.error`
  with type and status only, `/health` `behind`, the next ingest and the sweep sync again; two concurrent syncs
  serialise; backend `pg` → no Azure call), `tests/integration/test_migrations.py` (008 applies)
- [x] **T7** — packaging and Kubernetes: `Dockerfile` `EXTRAS` argument, compose passes it, `.env.example` Azure
  section; chart values `azure.*`, derived env, `mcp-profile-kb` service account and egress, Key Vault SecretStore,
  `values-azure.yaml`, `make helm-check` renders it, Terraform deployer Role still covers every rendered kind ·
  AC17, AC18 · tests: `tests/unit/test_helm_chart.py` (the overlay renders and validates; label on the three Azure
  pods only; client-id annotations; derived `BLOB_STORE`, `RETRIEVAL_BACKEND`, `DOCUMENT_PARSERS`,
  `MODEL_PROVIDERS`, `AZURE_TOKEN_CREDENTIALS`; profile-kb's own account and HTTPS egress; the Key Vault store with
  workload identity and hyphenated remote names; no Azure key in any value or env; default values render as
  before), `tests/unit/test_makefile.py` (helm-check includes the overlay; the Dockerfile installs `--extra` from
  `EXTRAS`, empty by default; compose passes `EXTRAS`), `tests/unit/test_settings.py` (every `AzureSettings` field
  and `BLOB_STORE`, `MODEL_PROVIDERS`, `RETRIEVAL_BACKEND`, `DOCUMENT_PARSERS` appear in `.env.example`)
- [x] **T8** — live tests: `tests/live/test_azure_live.py` · AC19 · each test skipped unless its adapter's variables
  are set; one call per adapter; the test blob deleted and the test index (named for the run) dropped at teardown
- [x] **T9** — documentation: `docs/azure.md` (resources, RBAC role per identity, settings, data flow and what leaves
  the tenant, costs and limits, Blob lifecycle and soft-delete, troubleshooting), ADR 0019,
  `docs/governance/data-retention.md` (Azure stores), `docs/deploy.md` (Workload Identity token note),
  `docs/DECISIONS.md` · AC20 · tests: `tests/unit/test_doc_refs.py`, `tests/unit/test_governance_docs.py`
- [ ] **T10** — review: `reviewer` and `security-reviewer` subagents on the stage's diff; fix the findings; re-run the
  gate
- [ ] **T11** — wrap-up: CHANGELOG (v3 · stage 16), README (Azure section), `docs/spec.md` row 16, plan P13 ticked,
  spec status `implemented`

## Verification
```bash
uv sync --frozen                      # the dev group carries the Azure SDKs
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q
make helm-check
uv run python evals/gate.py
uv run pytest -m live tests/live/test_azure_live.py   # with the Azure variables set (not in CI)
```
