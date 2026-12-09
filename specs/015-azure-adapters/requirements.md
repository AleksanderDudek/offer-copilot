# 015 — Azure adapters: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §6.2, §7.1, §7.3, §7.6, stage 16  ·  **Owner:** Offer Copilot  ·
**Depends on:** spec 014 complete (stage 15)

## Problem
A corporate client on Microsoft Azure wants the copilot to run inside its own tenant: models from Microsoft Foundry,
search in Azure AI Search, documents read by Azure AI Document Intelligence, files in Blob Storage, and no API key
where a managed identity would do. Today the `azure` model provider exists only as three lines of configuration
(no catalog entry, no profile, key authentication only, never tested), and the `Retriever`, `DocumentParser` and
`BlobStore` protocols each have local implementations only. Without shared contract tests, a second implementation
would drift from the first and fail only in the client's cloud.

## User stories
- As a client's platform engineer, I want `MODEL_PROFILE=azure` to run every task on my Foundry deployments,
  authenticated with Microsoft Entra ID (a managed or workload identity) or an API key, and a setting that refuses
  any other model provider, so that prompts stay in the tenant and no long-lived model key is needed.
- As an operator, I want uploads in a Blob Storage container, profile search in Azure AI Search and document parsing
  (including scanned PDFs) by Document Intelligence, each switched on by configuration and checked at start-up, so
  that one image serves both a local and an Azure deployment and a misconfiguration shows before the first user.
- As a maintainer, I want one contract test suite per protocol that runs every implementation, the Azure ones
  against SDK fakes, so that a change to one implementation cannot silently break the other and CI needs no Azure
  account.
- As the candidate (end user), I want every fact found through Azure search to cite one of my own chunks with the
  text stored for it, and a deleted document to disappear from the search index too.

## Acceptance criteria
Unit tests need no Azure account and no key: SDK clients are replaced by in-memory fakes that record requests
(`tests/azure_fakes.py`), and the model endpoint by `respx`. The Azure SDKs are an optional extra
(`uv sync --extra azure`), also listed in the dev group so CI tests and type-checks them; "extra absent" is
simulated with an import blocker.

### Models (Microsoft Foundry, OpenAI v1 endpoint)
- **AC1 (key)** — Given `MODEL_PROFILE=azure`, `AZURE_AI_ENDPOINT` and `AZURE_AI_API_KEY`, when a task's model is
  built for LangChain and for Pydantic AI and called against a mocked `POST <endpoint>chat/completions`, then the
  request goes to the endpoint with `Authorization: Bearer <key>` (the OpenAI client's header, accepted by the v1
  endpoint) and no `api-version` parameter; its body names the deployment, carries `max_completion_tokens` and no
  `temperature`; `get_structured` returns the parsed schema and records usage and cost at the catalog price.
- **AC2 (Microsoft Entra ID)** — Given the same endpoint and no `AZURE_AI_API_KEY`, when a run is requested and a
  model is called, then `POST /runs` accepts it and `/health` reports no missing key; the request carries
  `Authorization: Bearer <token>` from an Azure credential for the scope `https://ai.azure.com/.default`, the token
  provider is called for each request (the credential caches and refreshes the token), and the token appears in no
  log record, error, trace attribute or usage record. Given the extra is absent, when the model is built, then the
  error names `uv sync --extra azure`.
- **AC3 (profile and catalog)** — Given `config/models.yaml`, when it is loaded, then the `azure` profile maps every
  task to one of `azure:gpt-5.4-mini`, `azure:gpt-5.4`, `azure:gpt-5.5`, each in the catalog with capabilities that
  cover the task's `requires`, no `temperature` capability, prices and a comment naming their source and date;
  `judge` runs on a different model than `writing`; no task of the profile has a fallback outside `azure`; and the
  chart's copy of the file equals it.
- **AC4 (allowed providers)** — Given `MODEL_PROVIDERS=azure`, when a request asks for another profile or an
  override naming another provider, then it is refused with 422 naming the allowed providers, and start-up refuses
  a default configuration whose tasks use another provider.

### Blob Storage
- **AC5 (contract)** — Given the blob store contract suite, when it runs against `LocalBlobStore` and
  `AzureBlobStore` (fake container client), then both: `put` returns `<scheme>://<key>` with the key from
  `blob_key` (content hash and a sanitised name); identical bytes give the same URI; `get` returns the bytes; an
  unknown key raises `BlobNotFoundError`, as do keys with a `..` path segment, a leading `/` or a backslash, while
  `CV..final.pdf` round-trips; `delete` returns True, then False; `delete` of another scheme returns False and logs
  a warning. The Azure store writes blob `<key>` in the configured container only, with `overwrite=True`.
- **AC6 (selection and failures)** — Given `BLOB_STORE=azure` with `AZURE_STORAGE_ACCOUNT_URL` and
  `AZURE_STORAGE_CONTAINER` (Entra ID), or `AZURE_STORAGE_CONNECTION_STRING` (key), when the API and `mcp-offers`
  start, then both build the same kind of store and an upload through the API is read back by
  `parse_document(file_ref=…)`. Given a missing setting or extra, when the API, `mcp-offers` or the ingest script
  starts, then it exits naming the setting or `uv sync --extra azure`. Given the storage service fails, when a file
  is uploaded or read, then the API answers 503 and the MCP tool a retryable error, neither with the service's text;
  a failed delete during the retention sweep is logged and the sweep goes on.

### Document Intelligence
- **AC7 (contract)** — Given the parser contract suite, when it runs against the built-in parsers and
  `AzureDocumentIntelligenceParser` (fake client returning the layout model's documented Markdown) on the PDF and
  DOCX fixtures, then each returns non-empty Markdown with no HTML tags (tables as pipe tables, page comments
  removed), its parser name and the page count when the format has pages. The Azure parser sends the bytes to
  `prebuilt-layout` with Markdown output and a page range capped at the page limit, and handles PDF and DOCX only.
- **AC8 (order and failures)** — Given `parsers.prefer: [builtin, azure_document_intelligence]`, when a PDF has a
  text layer, then pypdf parses it and Azure is not called; when it has none, then Azure parses it (OCR). Given
  `[azure_document_intelligence, builtin]`, when the service fails (HTTP error, timeout, throttling), then the
  built-in parser is used and a warning records the format and the error type, without the file name or text.
  When every parser for the format fails, the user gets a `ParseError` naming the file and what to do (paste the
  text, or try again later), without the service's response text.
- **AC9 (selection)** — Given `DOCUMENT_PARSERS` or `parsers.prefer` naming `azure_document_intelligence`, when the
  API, `mcp-offers` or the ingest script starts without `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` or the extra, then it
  exits naming it. Uploaded offers parsed by `mcp-offers` use the same parsers as the profile ingest.

### Azure AI Search
- **AC10 (contract)** — Given the retriever contract suite on the same seeded chunks, when it runs against
  `PgHybridRetriever` and `AzureAISearchRetriever` (fake search client ranking by RRF over term overlap and cosine
  similarity, the same Postgres), then both return at most `k` hits ordered by score, each with the `chunk_id`,
  `doc_id`, `doc_title`, `doc_path`, `heading` and `text` of a chunk in Postgres, the chunk sharing the query's rare
  term first, and a reranker re-scores either. The Azure request carries the query as search text, the local
  embedder's vector on field `embedding` with `k_nearest_neighbors = candidates`, a filter on the current embedding
  model (quotes escaped) and `select=["id"]`.
- **AC11 (provenance)** — Given an index entry whose id Postgres no longer has, or whose text differs from Postgres,
  when the Azure retriever answers, then the stale hit is dropped and every returned text is the one in Postgres.
- **AC12 (search failures)** — Given the search service fails (timeout, throttling, 5xx), when `search` is called,
  then the hits come from `PgHybridRetriever` and a warning records the error type; the tool result is the same
  shape.
- **AC13 (index sync)** — Given `retrieval.backend: azure_ai_search`, when an ingest finishes (`scripts/ingest.py`,
  `POST /admin/rebuild-index`, the Kubernetes index job, a profile upload or delete), then the index named by
  `AZURE_SEARCH_INDEX` exists with the embedder's vector dimensions (recreated when they differ), every chunk
  embedded with the current model is uploaded in batches of at most 1000, keys no longer in Postgres are deleted,
  the sync holds a Postgres advisory lock, and afterwards the profile index version moves and is recorded as synced.
  Given the sync fails, then the ingest report carries the error type and HTTP status, `/health` reports the index
  as behind, and the next ingest or retention sweep syncs again.
- **AC14 (selection)** — Given `retrieval.backend: pg` (default), when the system runs, then no Azure client exists.
  Given `azure_ai_search` (or `RETRIEVAL_BACKEND=azure_ai_search`), when `mcp-profile-kb` starts, then its `search`
  uses the Azure retriever and `graph_search`, `explain_path` and `global_search` still read Postgres; a missing
  `AZURE_SEARCH_ENDPOINT` or extra stops it naming the setting.

### Isolation, logging, packaging, deployment
- **AC15 (isolation)** — Given the architecture test, when it reads every module's imports, then `azure` is imported
  only by `retrieval/azure/*` and inside `agentkit/llm/provider_features.py`. Given the SDK is blocked from import,
  when the API app, the MCP servers and `validate_backends()` are set up with the default settings, then no `azure`
  module is loaded and nothing fails.
- **AC16 (credentials and logs)** — Given each Azure client, when it is built, then it gets a key credential when
  its key setting is set and otherwise an async or sync `DefaultAzureCredential` matching the client; start-up logs
  which mode each backend uses, never the key. Given INFO logging, when the adapters work, then no record holds a
  key, token, SAS signature, blob name or file name (the `azure` loggers sit at WARNING).
- **AC17 (packaging)** — Given `docker build --build-arg EXTRAS=azure`, when the image is built, then the SDKs are
  installed (the default build has none); `docker compose` passes `EXTRAS` through; `.env.example` lists every
  Azure setting.
- **AC18 (Kubernetes)** — Given `values-azure.yaml`, when `make helm-check` renders and validates it, then the API,
  `mcp-offers` and `mcp-profile-kb` pods carry the Workload Identity label and their service accounts the client-id
  annotation (`mcp-profile-kb` gets its own service account), the backend settings follow chart values, the profile
  KB may open HTTPS egress, the Secret comes from Azure Key Vault through the External Secrets Operator with workload
  identity, and no value holds an Azure key; the default values render as before.
- **AC19 (live, optional)** — Given an adapter's Azure variables set, when `pytest -m live
  tests/live/test_azure_live.py` runs, then that adapter is called once against real resources (a structured model
  call, a blob round trip, a layout analysis, an index sync and a search) and its test resources are removed (the
  blob deleted, an index named for the run dropped; the index of `AZURE_SEARCH_INDEX` is never touched); an adapter
  whose variables are missing has its test skipped. Not run in CI.
- **AC20 (documentation)** — Given `docs/azure.md`, ADR 0019 and `docs/governance/data-retention.md`, when the
  documentation tests run, then every setting and path they name exists, and they cover the resources, the RBAC role
  per identity, the data flow (what stays in the tenant and what does not), costs and limits, and the retention of
  the Azure stores.

## Out of scope
- Terraform for Azure (AKS, Foundry, Search, Storage, Key Vault): the chart overlay and `docs/azure.md` describe the
  resources; the IaC target stays GCP (spec 014).
- Azure Database for PostgreSQL specifics: any Postgres 16 with pgvector works through `DATABASE_URL` (password auth;
  Entra ID for Postgres is a later step, named in `docs/azure.md`).
- Profile files read from Blob Storage by the ingest: the profile folder stays a directory, mounted from a container
  by the Azure Blob CSI driver on AKS, as GCS FUSE does on GKE (one code path; ADR 0019).
- Integrated vectorisation in Azure AI Search and the semantic ranker: vectors come from the app's embedder so both
  backends rank the same vectors; the local cross-encoder reranker applies to either.
- Claude models through Foundry's Anthropic endpoint (`https://<resource>.services.ai.azure.com/anthropic`): a later
  `anthropic`-protocol provider entry, named in `docs/azure.md`.
- Migrating existing `local://` uploads to Blob Storage (uploads expire, `docs/governance/data-retention.md`).
- A retrieval-quality comparison of the two backends: only possible against a real index (`evals/rag_ablation.py`
  could take a `--backend` later); the contract suite proves the same shape and provenance, not equal recall.

## Constitution check
- [x] LLM calls only through `agentkit.llm` with a named task: the `azure` provider is configuration plus the token
  provider in `provider_features.py`; models are built through `init_chat_model` kwargs; no new task or prompt.
- [x] Data and network access only through MCP tools: search runs inside `mcp-profile-kb`, uploaded files are read by
  `mcp-offers`; graph code cannot import `azure` (AC15).
- [x] Provenance (`chunk_id`) for every fact: Azure hits are re-read from Postgres and stale ones dropped (AC11).
- [x] Untrusted input isolated; no write tools for writer/reviewer: unchanged; parsed offers still go through
  `mcp-offers` and `<untrusted_offer>`.
- [x] Secrets only in the environment: Azure keys are optional `SecretStr` settings, never logged (AC16); the
  Kubernetes overlay holds none (AC18).
- [x] Audit: uploads and deletions keep their audit entries; no new tracker change or human decision.
- [x] Testable without API keys: SDK fakes and `respx` (AC1–AC18); real resources only under `live` (AC19).
- [x] Evals: `models.yaml` gains a profile and catalog lines and the Postgres retriever's rerank step is refactored,
  so T2 and T5 end with `run-evals` and a green eval-gate.
