# 015 — Azure adapters: design

## Context
Four seams exist already (docs/spec.md §4, §6, §7):

| Seam | Protocol | Local implementation | Built by |
|---|---|---|---|
| Models | `provider:model` in `config/models.yaml` | `anthropic`, `openai`, `ollama`, … | `agentkit/llm/registry.py` |
| Files | `retrieval.blobs.BlobStore` | `LocalBlobStore` (`local://`) | `app/main.py`, `mcp_servers/offers/server.py` |
| Parsing | `retrieval.parsers.DocumentParser` | built-ins, docling (optional) | `build_parsers(prefer)`: the profile ingest (API) and `mcp-offers` |
| Search | `retrieval.retriever.Retriever` | `PgHybridRetriever` | `make_retriever()` in `mcp-profile-kb` |

The `azure` provider entry (`via: openai`, `AZURE_AI_ENDPOINT`, `AZURE_AI_API_KEY`) exists but has no catalog
model, no profile and no Entra ID path. This spec adds an Azure implementation behind each seam, switched on by
configuration and checked at start-up, with one contract suite per seam.

## Approach

```mermaid
flowchart LR
  subgraph tenant[Client's Azure tenant]
    F[Microsoft Foundry<br/>OpenAI v1 endpoint]
    S[Azure AI Search<br/>index: ids, text, vectors]
    D[Document Intelligence<br/>prebuilt-layout]
    B[Blob Storage<br/>uploads container]
    KV[Key Vault]
  end
  API[API + graph] -- get_model / TaskAgent --> F
  API -- uploads --> B
  API -- ingest: parse --> D
  API -- ingest: sync index --> S
  PG[(Postgres: documents, chunks,<br/>embeddings, knowledge graph)]
  API --> PG
  KB[mcp-profile-kb] -- hybrid query --> S
  KB -- re-read hits by chunk_id --> PG
  OF[mcp-offers] -- file_ref --> B
  OF -- parse uploaded offer --> D
  ESO[External Secrets] --> KV
```

**Postgres stays the system of record.** Chunks, embeddings and the knowledge graph (whose edges cite `chunk_id`)
live in Postgres as today. Azure AI Search holds a projection of the chunks (id, document id, searchable heading and
text, vector, embedding model) for ranking only: the retriever takes the ranked ids from Azure and reads the hits
back from Postgres (`ProfileRepository.get_chunks`). A stale or altered index entry can therefore never reach a
prompt or a citation (AC11), the graph tools need no second store, and when Azure search fails the Postgres search
answers instead (AC12).

**One credential rule for every Azure client.** A key (or connection string) when its setting is set, otherwise
Microsoft Entra ID through `DefaultAzureCredential`: workload identity on AKS, managed identity on a VM, `az login` on
a laptop. `AZURE_TOKEN_CREDENTIALS` (an azure-identity setting) pins the chain to one credential; the chart sets
`WorkloadIdentityCredential` in the pods with an identity and `EnvironmentCredential` in the others, so no pod tries
developer credentials or the node's managed identity (after review: `prod` still allowed the IMDS probe). Async
clients (Blob, Search) get `azure.identity.aio` credentials, the sync Document Intelligence client and the model
token provider get sync ones; credentials are created once per process and closed with their clients. Keys are `SecretStr` and never logged; start-up logs `key` or `entra` per backend.

**The SDKs are an optional extra.** `azure-identity`, `azure-storage-blob`, `azure-search-documents` (12.x, the
TypeSpec-generated major), `azure-ai-documentintelligence` and `aiohttp` (the async transport of `azure-core`):
`uv sync --extra azure`, `docker build --build-arg EXTRAS=azure`. The same packages are in the dev group, so CI's
`uv sync --frozen` type-checks and tests the adapters with no workflow change. Every Azure import is inside
`retrieval/azure/*` or inside one function of `agentkit/llm/provider_features.py` (AC15).

**Fail at start-up, not at the first user.** `retrieval.backends.validate_backends(settings)` checks, for each
backend the configuration selects (blob store, parsers, search), that the extra imports and its settings are
present, and raises `BackendConfigError` naming the fix. It runs in the API lifespan, in `mcp_servers.common.run()`
before a server serves (so `mcp-offers` and `mcp-profile-kb`, which build their dependencies lazily, fail early),
and in `scripts/ingest.py`. A cloud deployment must not quietly write uploads to a pod's disk or search an empty
local index, so there is no fallback for misconfiguration; runtime failures of a working configuration degrade as
described per adapter.

### Models
- `ProviderConfig.entra_scope` (new, optional; `https://ai.azure.com/.default` for Foundry). One rule,
  `ProviderConfig.has_credentials(env)` = "no key needed, or the key is set, or `entra_scope` is set", replaces the
  check in `capabilities.has_credentials`, `check_task` and `registry._credentials`, so `RunManager.validate_models`
  and `/health` accept an Entra-only Azure profile.
- `provider_features.entra_token_providers(scope) -> (sync, async)`: one cached `DefaultAzureCredential` per scope,
  `azure.identity.get_bearer_token_provider`, and an async wrapper that runs the sync provider in a thread. The
  registry passes the sync one as the `api_key` kwarg of `init_chat_model` (LangChain's `ChatOpenAI` accepts a
  callable and runs it in an executor for async calls) and the async one to Pydantic AI's
  `OpenAIProvider(api_key=…)`. The OpenAI SDK calls it before each request and sends `Authorization: Bearer`.
- The v1 endpoint takes the plain OpenAI client, so the existing `via: openai` path serves Azure: no `api-version`,
  the key travels as a bearer token too. Reasoning deployments take `max_completion_tokens` (LangChain's
  `ChatOpenAI` maps `max_tokens` to it) and only the default temperature (the catalog has no `temperature`
  capability, so the router sends none); the respx test asserts the body.
- `config/models.yaml`: catalog entries `azure:gpt-5.4-mini`, `azure:gpt-5.4` and `azure:gpt-5.5` (deployment name =
  model name, Foundry's default; another name is one catalog line plus `MODEL__<TASK>`, or `config.overrides` in
  the chart), Global Standard prices from the Azure Retail Prices API with the date (gpt-5.4 and gpt-5.5 at their
  short-context rate, which every task budget stays under), capabilities `tools, structured_output, effort,
  long_context`, `price_cache_read` for the automatic prompt cache (no `prompt_caching` capability: that one means
  Anthropic cache markers). The `azure` profile: extraction, supervision, review, guardrail and graph tasks on
  gpt-5.4-mini, matching and writing on gpt-5.4, the judge on gpt-5.5 (a different, stronger model than the writer,
  docs/spec.md §6.2). `fallbacks: []` throughout. `scripts/sync_chart_config.py` copies the file into the chart.
- `MODEL_PROVIDERS` (agentkit setting, comma-separated, empty = any): `validate_models_config` reports every
  candidate model of another provider as an error, so start-up refuses such a configuration and
  `check_model_choice` turns a request's profile or override into a 422. The Azure overlay sets `azure`.
- The guardrails already skip pseudonymisation for `azure` (`config/guardrails.yaml: skip_providers`):
  `docs/azure.md` explains why (the data stays in the client's tenant) and lists what does not stay there unless
  configured (tracing exports only to the configured Langfuse/OTLP endpoint; the overlay leaves it unset).

### Blob Storage — `retrieval/azure/blobs.py::AzureBlobStore`
- `scheme = "azblob"`; URI `azblob://<key>`, key from `blob_key()` (as local). The container comes from settings; the
  URI carries no account or container, so a stored URI cannot point the app at another container.
- `azure.storage.blob.aio.ContainerClient` with a connection timeout, a read timeout and the SDK's retry policy,
  created once per process and closed on shutdown. `put` → `upload_blob(key, data, overwrite=True,
  content_settings=ContentSettings(content_type="application/octet-stream"))`; `get` →
  `(await download_blob(key)).readall()`; `delete` → `delete_blob(key)`. `ResourceNotFoundError` →
  `BlobNotFoundError` (get) or `False` (delete); other service errors → `BlobUnavailableError` (its message names
  only the error type and HTTP status), which the API maps to 503 with `Retry-After: 60`
  (`ServiceUnavailableError`) and `mcp-offers` to a retryable `ToolError`. The API opens the store in its lifespan
  and closes it on shutdown; `mcp-offers` opens it on first use and keeps it for the process, because FastMCP's
  lifespan runs per session (per request on stateless HTTP).
- Shared key validation `blob_key_from_uri(uri, scheme)` (both stores): another scheme, an empty key, a leading `/`,
  a backslash or a `..` *segment* is refused; `CV..final.pdf` is a valid name. `delete` of another scheme returns
  False with a warning, so a retention sweep over old `local://` rows goes on. `UploadService.delete_if_unused`
  logs a failed blob delete instead of failing the sweep; a lifecycle rule on the container (documented) removes
  anything a failed delete left behind.
- `retrieval.blobs.make_blob_store(kind, local_root, azure_settings)`; `BLOB_STORE` (app settings, `local` default)
  chooses; the API and `mcp-offers` both call it.

### Document Intelligence — `retrieval/azure/parser.py::AzureDocumentIntelligenceParser`
- `name = "azure-document-intelligence"`, `formats = {"pdf", "docx"}`. Sync `DocumentIntelligenceClient` (the
  protocol is sync; the ingest and `mcp-offers` run parsing in a worker thread). `begin_analyze_document(
  "prebuilt-layout", AnalyzeDocumentRequest(bytes_source=data), output_content_format=DocumentContentFormat.MARKDOWN,
  pages=f"1-{MAX_PDF_PAGES}").result(timeout=60)`: the page range caps what is analysed and billed. `result()`
  returns whatever it has when the wait runs out, so `poller.done()` decides a timeout. The client's retry policy is
  capped at 3 retries (the SDK default of 10 would hold a request for minutes while a fallback is waiting).
- The layout Markdown carries HTML: `<table>` for tables, `<!-- PageBreak -->`, `<!-- PageHeader="…" -->` and other
  comments, `<figure>`, and `:selected:`/`:unselected:` marks. `_normalise()` turns tables into pipe tables (cells read
  with `selectolax`, written by the DOCX parser's `_table_markdown`), drops comments and marks, unwraps other tags;
  the fake returns that documented shape so the contract test sees it.
- Fallback: `TryNextParser(ParseError)` means "this parser cannot, another may". The Azure parser raises it when the
  service fails (HTTP error, timeout, throttling); pypdf raises it for a PDF without a text layer. `parse_document`
  then tries the next parser that handles the format (in `prefer` order) and raises the last error when none is
  left. So `[builtin, azure_document_intelligence]` sends only scans to Azure (cheaper, less data leaves the
  process), and `[azure_document_intelligence, builtin]` uses layout analysis for every PDF and DOCX with pypdf or
  python-docx behind it. Errors shown to users name the file and the next step, never the service's response.
- `ParserName` gains `azure_document_intelligence`; `DOCUMENT_PARSERS` (comma-separated, environment or `.env`,
  `retrieval.config.RetrievalEnv`) overrides `parsers.prefer`. `build_parsers(prefer)` stays cached by the preference
  and reads `AzureSettings` itself. The start-up check also refuses Entra ID on the regional endpoint.
- A pass-on is logged at WARNING for a service failure and at INFO for a scan pypdf cannot read, with the parser,
  the format and the reason (error type and HTTP status) only.
  Entra ID needs the resource's custom-subdomain endpoint; `docs/azure.md` says so.

### Azure AI Search — `retrieval/azure/search.py`
- Index schema (`AzureSearchIndex.ensure_index(dimensions)`): `id` (key, the chunk UUID), `doc_id` (filterable),
  `heading` and `text` (searchable, `standard.lucene`: profile text mixes Polish and English), `embedding_model`
  (filterable), `embedding` (`Collection(Edm.Single)`, the dimensions, HNSW, cosine). The dimensions come from a probe
  embedding (`len(await embedder.embed_query("dimension probe"))`); an existing index whose vector dimensions differ
  (a new embedder) is deleted and recreated.
- `AzureSearchIndex.sync(pool, embedder) -> SearchSyncReport`: under `pg_advisory_lock` on a dedicated connection
  (two ingests cannot interleave), reads the chunks embedded with the current model, uploads them with
  `merge_or_upload_documents` in batches of at most 1000 (each result's `succeeded` checked), lists the index keys
  and deletes those not in Postgres. Then one statement bumps `kb_state.version` and sets `search_synced_version`
  to the new version (migration 008 adds the column). `/health` reports the index as `behind` while
  `search_synced_version < version`; the retention sweep and the next ingest sync again.
- The version and the chunks are read in one REPEATABLE READ snapshot, and the synced mark is conditional
  (`UPDATE kb_state … WHERE version = <the version read>`): a profile write that lands during the upload leaves the
  index `behind` instead of marking it in sync. The sync's queries run on the connection that holds the advisory
  lock, so it needs one pooled connection however small the pool. A partial batch failure (HTTP 207, an
  `IndexingResult` with `succeeded=False`) is a `SearchSyncError` counting the documents, not raised by the SDK.
- `retrieval.azure.search.sync_index(pool, embedder, config, open_index)` runs one sync and reports a service
  failure instead of raising (`SearchSyncReport.error`: type and HTTP status, or the count). `retrieval.ingest`
  calls it after the embeddings (`IngestReport.search_index`) and offers `resync_search_index_if_behind` to the
  API's retention sweep. `/health` reads the state through `mcp-profile-kb`'s `kb_stats` (`search_index`).
- `AzureAISearchRetriever(pool, embedder, client, config, reranker, fallback)`: one hybrid request on the aio
  `SearchClient` (`search_text=query`, `VectorizedQuery(vector=…, k_nearest_neighbors=candidates,
  fields="embedding")`, `filter="embedding_model eq '<id with ' doubled>'"`, `select=["id"]`, `top=k`, or
  `candidates` when a reranker follows), with a timeout. The ids are read back with `ProfileRepository.get_chunks`,
  missing ids dropped, Azure's order kept, `ranks = {"azure": n}`, `score` = `@search.score`. Any service error →
  a warning and `fallback.search()` (the `PgHybridRetriever`). The whole request, retries included, runs under a
  10 s `asyncio.timeout`; the client's retry policy is capped at 2 retries. The query vector goes as a list of
  Python floats (the embedder returns a float32 array, the request body is JSON). In SDK 12.1 the aio client is
  `SearchClient(endpoint, index_name, credential)` and results are dicts with `id` and `@search.score`.
- `Retriever` gains `aclose()`; `ProfileKB.close()` closes the search client and its credential.
- `rerank_hits(reranker, query, hits, k) -> list[ChunkHit]`: the rerank step and its "a broken reranker degrades to
  the fused ranking" rule, shared by both retrievers.
- `make_retriever(pool, embedder, config) -> Retriever` picks the backend from `retrieval.backend`
  (`pg` | `azure_ai_search`, `RETRIEVAL_BACKEND` overrides), and the index from `AZURE_SEARCH_INDEX`
  (`azure_ai_search.index` default `offer-copilot-chunks`, validated against Azure's naming rule): one index per
  environment on a shared service. Both overrides live in `retrieval.config.RetrievalEnv`, so they are part of
  the effective configuration and of the profile KB's cache key.
- Ingest: after the embeddings, when the backend is Azure, `ingest_profile` runs the sync; its outcome is
  `IngestReport.search_index` (`{uploaded, deleted, error}`, the error as type and HTTP status only).

### Logging
`setup_logging` puts the `azure` loggers at WARNING (the SDK's HTTP policy logs request URLs, which hold blob names,
at INFO). Adapter warnings carry the error type and HTTP status, never a key, token, SAS, blob name or file name.

### Configuration

| Setting | Where | Meaning |
|---|---|---|
| `MODEL_PROFILE=azure` | env | every task on Foundry deployments |
| `MODEL_PROVIDERS` | env | allowed providers, e.g. `azure` (empty = any) |
| `AZURE_AI_ENDPOINT` | env | `https://<resource>.openai.azure.com/openai/v1/` (or `.services.ai.azure.com`) |
| `AZURE_AI_API_KEY` | env (secret) | optional: Entra ID when empty |
| `BLOB_STORE` | env | `local` (default) \| `azure` |
| `AZURE_STORAGE_ACCOUNT_URL`, `AZURE_STORAGE_CONTAINER` | env | Entra ID |
| `AZURE_STORAGE_CONNECTION_STRING` | env (secret) | key authentication instead |
| `retrieval.backend` / `RETRIEVAL_BACKEND` | `config/retrieval.yaml` / env | `pg` (default) \| `azure_ai_search` |
| `retrieval.azure_ai_search.index` / `AZURE_SEARCH_INDEX` | yaml / env | index name, one per environment |
| `AZURE_SEARCH_ENDPOINT` | env | `https://<service>.search.windows.net` |
| `AZURE_SEARCH_API_KEY` | env (secret) | optional: Entra ID when empty (role-based access enabled on the service) |
| `parsers.prefer` / `DOCUMENT_PARSERS` | yaml / env | e.g. `builtin,azure_document_intelligence` |
| `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` | env | `https://<custom-subdomain>.cognitiveservices.azure.com/` |
| `AZURE_DOCUMENT_INTELLIGENCE_KEY` | env (secret) | optional: Entra ID when empty |
| `AZURE_TIMEOUT_S` | env | per-request timeout of the Azure clients (default 30) |

`retrieval.azure.settings.AzureSettings` reads these from the environment and `.env`, like the other settings. The
environment overrides let the Helm overlay switch backends without replacing `retrieval.yaml`; the effective
configuration is what the profile KB's cache fingerprint hashes.

### Kubernetes overlay — `deploy/helm/offer-copilot/values-azure.yaml`
- New chart values: `azure.workloadIdentity.enabled` (the pod label `azure.workload.identity/use: "true"` on the API,
  `mcp-offers` and `mcp-profile-kb`; `AZURE_TOKEN_CREDENTIALS` per pod), `azure.blob.{enabled,accountUrl,container}`,
  `azure.search.{enabled,endpoint,index}`, `azure.documentIntelligence.{enabled,endpoint}`, `azure.models.endpoint`.
  The templates derive `BLOB_STORE`, `RETRIEVAL_BACKEND`, `DOCUMENT_PARSERS`, `AZURE_*` endpoints and
  `MODEL_PROVIDERS=azure` from them, so the switches cannot disagree.
- `mcp-profile-kb` gets a service account of its own (`serviceAccount.profileKb.annotations`) when search runs on
  Azure; the client-id annotations of the three accounts name managed identities with the roles in `docs/azure.md`.
  Its network policy allows HTTPS egress then.
- `externalSecrets.provider: gcp | azure`: with `azure`, the SecretStore `<fullname>-azure` (GCP's stays
  `<fullname>-gcp`) uses the Key Vault provider with workload identity, as the chart's secrets service account, and
  each key's remote name is `<prefix><KEY with _ as ->` (Key Vault names allow letters, digits and hyphens).
- Image: `ARG EXTRAS` (comma- or space-separated extras of `pyproject.toml`, empty by default) adds `--extra` to both
  `uv sync` steps; compose passes `EXTRAS` from `.env` or the shell. `values-azure.yaml` expects an image built with
  `EXTRAS=azure`; a default image fails at start-up: `require_sdk` names the missing extra and how to add it.
- The Workload Identity webhook projects a token for Entra ID (audience `api://AzureADTokenExchange`) into labelled
  pods although the chart disables the Kubernetes API token; `docs/deploy.md` (hardening) and `docs/azure.md` say so.
- Profile files: a PVC from the Azure Blob CSI driver with its managed identity (no account key), the AKS counterpart
  of GCS FUSE on GKE; documented in `docs/azure.md`, set through the existing `persistence.pvc` values. With
  `BLOB_STORE=azure` the uploads directory on that volume is unused.

## Interfaces
- Python: `retrieval.backends.validate_backends(needs, *, blob_store, azure=None) -> dict[str, str]` (the backend and
  auth mode per need, for the start-up log) — raises `BackendConfigError`
- Python: `retrieval.azure.common.require_sdk(feature: str, module: str) -> None`;
  `credential_for(key) -> AzureKeyCredential | TokenCredential` (sync clients),
  `credential_for_async(key) -> AzureKeyCredential | AsyncTokenCredential` (aio clients)
- Python: `retrieval.blobs.make_blob_store(kind, local_root, azure) -> BlobStore`; `blob_key_from_uri(uri, scheme) -> str`;
  `BlobUnavailableError`
- Python: `retrieval.azure.blobs.AzureBlobStore(container_client)`; `.from_settings(azure)`; `aclose()`
- Python: `retrieval.parsers.TryNextParser(ParseError)` (`reason`, `transient`); `build_parsers(prefer)`; `parsers_for(fmt, parsers)`
- Python: `retrieval.azure.parser.AzureDocumentIntelligenceParser(client, timeout_s=60)`; `.from_settings(azure)`;
  `normalise(markdown) -> str`
- Python: `retrieval.azure.search.AzureSearchIndex(index_client, search_client, name)`: `ensure_index(dimensions)`,
  `sync(pool, embedder) -> SearchSyncReport`
- Python: `retrieval.azure.search.AzureAISearchRetriever(pool, embedder, client, config, reranker, fallback)`
- Python: `retrieval.retriever.make_retriever(pool, embedder, config=None) -> Retriever`;
  `rerank_hits(reranker, query, hits, k) -> list[ChunkHit]`; `candidate_count(config, k, reranker) -> int`;
  `Retriever.aclose()`
- Python: `kg.repository.ProfileRepository.search_projection(conn, model) -> (version, rows)`,
  `mark_search_synced(conn, version) -> int | None` (bump + record, one conditional statement),
  `search_index_state() -> (version, synced) | None`
- Python: `retrieval.azure.search.sync_index(...) -> SearchSyncReport`; `retrieval.ingest.sync_search_index`,
  `resync_search_index_if_behind`
- Python: `agentkit.llm.config.ProviderConfig.has_credentials(env) -> bool`;
  `agentkit.llm.provider_features.entra_token_providers(scope) -> (Callable[[], str], Callable[[], Awaitable[str]])`
- HTTP: `IngestReport` (from `POST /admin/rebuild-index` and the ingest script) gains `search_index`; `/health` gains
  `search_index: ok | behind | null`; upload and file errors from Blob Storage are 503 with `Retry-After`. MCP: unchanged tool shapes.

## Data
- Migration 008: `ALTER TABLE kb_state ADD COLUMN search_synced_version bigint` (null until the first sync).
- The Azure index is derived data, rebuilt from Postgres by any ingest.
- Blob URIs in `uploads.blob_uri` gain the `azblob://` scheme. Existing `local://` rows stay readable only with
  `BLOB_STORE=local`; uploads expire (`RETENTION_DAYS`), and the sweep skips foreign schemes.

## Alternatives considered
| Option | Why not |
|---|---|
| Azure AI Search as the system of record (chunks and text only there) | the knowledge graph cites chunk ids in Postgres; two stores of truth would drift, and a compromised index could change cited text |
| Azure integrated vectorisation (the index embeds) | the two backends would rank different vectors; one embedder keeps the contract and the evals comparable |
| `AzureOpenAI` client with `api-version` | the v1 endpoint takes the plain OpenAI client, so the existing `via: openai` path serves Azure with no Azure-only client code |
| SDKs as core dependencies | every install and image would carry them for a minority deployment; the docling precedent (ADR 0006) is an optional extra |
| Ingest reads profile files through `BlobStore` | needs listing and change detection in every store; the Blob CSI driver mounts the container as the directory the ingest already reads, as GCS FUSE does on GKE |
| Silent fallback to the local store or index when Azure is misconfigured | a cloud deployment would lose uploads on pod restart or search an empty index without anyone noticing |
| Error (no fallback) when Azure search fails at run time | Postgres holds every chunk and vector already, so answering from it keeps runs going at no cost to correctness |

## Risks and mitigations
- The fakes drift from the real SDKs → fakes use the SDKs' own model classes and the documented response shapes; the
  `live` test (AC19) runs each adapter against real resources; versions pinned in `uv.lock`.
- The index lags Postgres (a failed sync, a delete through SQL) → hits are re-read from Postgres and missing ids
  dropped (AC11); `/health` shows `behind`; the sweep and the next ingest retry; the deleted text stays only in the
  client's own index until then, which `docs/governance/data-retention.md` states.
- Document Intelligence throttles (HTTP 429) or times out on long PDFs → the SDK's retry policy, a timeout on
  `result()`, the page range, then the next parser.
- Keys or personal data in logs → `SecretStr`, the `azure` loggers at WARNING, adapter messages with error type and
  status only, a caplog test at INFO (AC16).
- The OData filter takes the embedding model id → quoted with single quotes doubled; the id comes from
  configuration, never from a request.
- The RBAC role for Foundry inference differs by resource kind (Foundry User on a Foundry resource, Cognitive
  Services OpenAI User on an Azure OpenAI resource) → `docs/azure.md` names both; the live test confirms.

## After review (T10)
The reviewer and the security reviewer read T1–T9. What changed, each with its test:
- **Models.** The `azure` provider has no default endpoint: without `AZURE_AI_ENDPOINT`, or with one that is not an
  https URL on an Azure host, the router refuses before building a client and the start-up check reports it,
  instead of the OpenAI client calling `api.openai.com`. Entra ID without `azure-identity` is reported before any run.
- **Credentials per pod.** `AZURE_TOKEN_CREDENTIALS` is `WorkloadIdentityCredential` in the pods with an identity and
  `EnvironmentCredential` in the others (the chart's `oc.azureEnv` takes the component).
- **The evals job** keeps the local backends (its own database must never sync into, or delete from, the deployment's
  index or container) and, with the `azure` profile, reads `AZURE_AI_API_KEY` from the Secret.
- **Index safety.** `AZURE_SEARCH_INDEX` is required by the chart; an existing index with other fields is never
  deleted (the sync fails naming the setting); `heading`, `text` and `embedding` are not retrievable; an index from
  before that is recreated.
- **Behind, precisely.** Migration 009 adds `kb_state.chunks_version`, moved only by writes to `documents` and
  `chunks`; a graph build no longer shows the index as behind.
- **Search.** Hits for chunks Postgres does not have are logged, and when fewer than asked remain, Postgres answers.
- **Sync.** The lock is taken with `pg_try_advisory_lock` and a deadline, the whole sync has a timeout, and a
  connection that cannot release the lock is closed; the index clients get the short retry policy.
- **Parsing.** `normalise` strips tags with `_`, `:` or `.` in the name and escapes a tag that forms after one pass;
  `clean_text` is linear on long runs of blanks; only timeouts, network errors, 408, 429 and 5xx are transient (a
  refused credential is logged as a warning, and the user is not told to try again later); the change check hashes
  the parser and its text, so switching parsers re-chunks a file; mcp-offers reuses a parsed upload for an hour.
- **Blob Storage** reports service and network errors as unavailable; any other exception propagates.
- **Settings** read the repository's `.env` from any directory; CI audits the `azure` extra and scans an image built
  with it.

A second security review of those fixes found no blocker; what changed after it:
- The evals job's key is its own (`evals.providerKeys`), must be in `externalSecrets.keys`, and the chart refuses
  `AZURE_AI_API_KEY` in `secrets.providerKeys` while the API has a workload identity (the key would win over it).
- The SDK check answers False in an image without any azure package (`find_spec` raised there).
- Search falls back to Postgres when the index answers short while `kb_state` says it is behind (an index recreated
  and not refilled answered nothing).
- The parsed-upload cache drops every expired entry on each use, and keeps no result reached through a transient
  fallback.
- The sync takes its lock inside `try`; 403 and 404 from Document Intelligence count as misconfiguration.

## ADRs
- `docs/adr/0019-azure-adapters.md`: Postgres as system of record with Azure AI Search as a ranking projection; one
  credential rule (key or Entra ID); SDKs as an optional extra; fail fast on configuration, degrade on run-time
  failures; profile files through the Blob CSI driver.
