---
status: accepted
date: 2026-12-09
---

# 0019 — Azure adapters behind the existing seams, Postgres stays the system of record

## Context and problem statement
Spec v3 stage 16 asks that a client who runs on Azure can keep their data in their tenant. That means models,
uploaded files, document parsing and profile search on Azure services, and sign-in without keys. The app already
has a seam for each of these: the model router, the `BlobStore` protocol, the parser chain and the `Retriever`
protocol. Postgres holds runs, the tracker, the audit log, the knowledge graph and the chunks with their
`chunk_id` provenance ([ADR 0003](0003-postgres-for-everything.md)). The question is how far the Azure services
should replace Postgres, and how a deployment turns them on.

## Decision drivers
- the constitution: every fact in a result cites a `chunk_id`, and no untrusted text reaches a prompt by a new path
- one switch per service: a client may want Azure for models only, or for everything
- no change for the default, local and GKE deployments: no Azure SDK in their image, no new failure mode
- sign-in through Microsoft Entra ID with workload identity; keys optional, never in values or logs
- an outage of one Azure service degrades one feature, not the app
- everything testable offline: fakes for the SDKs, a live test per adapter that never runs in CI

## Considered options
1. **Adapters behind the existing seams; Postgres stays the system of record.**
   - AI Search holds a copy of `chunks` that every ingest syncs.
   - A search result is read back from Postgres by id.
   - Document Intelligence joins the parser chain.
   - Blob Storage implements `BlobStore`.
   - Foundry is one more provider of the model router (OpenAI v1 endpoint).
   - Each adapter is switched on by its own setting.
2. **AI Search as the primary store for chunks.**
   - Ingest writes to the index, and search returns the index's text.
   - Postgres keeps everything else.
3. **A separate Azure deployment profile**: one switch that turns on all four services together, with the
   Azure-specific code paths spread through the services.

## Decision outcome
Chosen: **option 1**.

- **Provenance holds with no new trust boundary.** The index holds a copy of `chunks`. A hit is the id of a chunk
  that Postgres has for the current embedding model; the text and title come from Postgres. An entry that is stale,
  deleted or altered in the index never reaches a prompt. Option 2 would turn the index into the source of the text
  that is cited. Anyone with write access to the index could then plant evidence, and a sync bug would be a provenance
  bug.
- **The sync is simple because Postgres decides.** Each ingest re-uploads every current chunk in batches of at
  most 1000 and deletes the keys Postgres no longer has. An advisory lock keeps it to one sync at a time. It
  records the `kb_state` version it read, so `/health` can say when the index is behind. A failed sync is reported,
  not raised; the next ingest or the retention sweep retries it. Search falls back to Postgres when the service
  fails or takes longer than 10 seconds.
- **Document Intelligence is a parser, not a pipeline.** `TryNextParser` lets a parser pass a file on: pypdf on a
  scan with no text layer, or Azure when it is unavailable. With `builtin` first, only scans are sent. Markdown and
  text are never sent.
- **Per-service switches** (`BLOB_STORE`, `RETRIEVAL_BACKEND`, `DOCUMENT_PARSERS`, `MODEL_PROFILE` with
  `MODEL_PROVIDERS`), derived in the chart from `azure.*`, so they cannot disagree. A switch that is on checks its
  SDK and endpoint at start-up and names the missing setting. Option 3 would force all four services on together;
  most clients start with models only.
- **Optional extra.** The Azure SDKs are the `azure` extra of `pyproject.toml`, built into the image only with
  `EXTRAS=azure`. Only `retrieval/azure/` and the model layer's `provider_features` import them (an architecture
  test). The default image has none.
- **Entra ID by default.** Without a key, every adapter uses `DefaultAzureCredential`; the chart adds the workload
  identity label only to the three pods that call Azure, each with its own managed identity and narrow roles
  (docs/azure.md). Keys are `SecretStr`. Logs and messages carry an error's type and HTTP status, never the
  service's text.
- **Microsoft Foundry through the OpenAI v1 endpoint.** It needs no `api-version`, so the existing OpenAI-compatible
  client serves it. A token provider supplies Entra ID tokens for the `https://ai.azure.com/.default` scope. The
  `azure` profile has no fallback outside Azure, and `MODEL_PROVIDERS=azure` refuses any other provider at start-up
  and per request.

### Consequences
- Good: the default and GKE deployments are unchanged. The four adapters pass the same contract tests as the local
  backends, with SDK fakes, and each adapter has one live test.
- Good: an Azure outage costs one feature at a time. Search answers from Postgres, a text PDF still parses, and an
  upload answers 503 with `Retry-After`.
- Good: the data a client cares about stays in their tenant when every switch is on; docs/azure.md says what still
  leaves and what Microsoft keeps.
- Bad / trade-off: the index is a second copy of the profile's text to delete. Deleting the profile re-indexes at
  once, but a sync that fails leaves the old chunks there until a retry succeeds (docs/governance/data-retention.md).
- Bad / trade-off: every sync uploads every chunk again. That is cheap for one profile (hundreds of chunks), but it
  is not built for a large corpus.
- Bad / trade-off: both backends fuse keyword and vector ranks with RRF, but they score each side differently
  (Postgres full text and pgvector against the service's BM25 and HNSW). Evaluation numbers measured on one do not
  transfer to the other.
- Bad / trade-off: the API's identity needs Search Service Contributor to create the index, and that role can read
  admin keys. Setting the service to role-based access only makes those keys useless.

## Links
- Spec: docs/spec.md §16 (stage 16) · Feature spec: `specs/015-azure-adapters/` · Guide: `docs/azure.md` · AKS
  overlay: `deploy/helm/offer-copilot/values-azure.yaml`
- Code: `code: retrieval/azure/search.py::AzureAISearchRetriever`, `code: retrieval/azure/search.py::AzureSearchIndex.sync`,
  `code: retrieval/azure/parser.py::AzureDocumentIntelligenceParser`, `code: retrieval/azure/blobs.py`,
  `code: retrieval/backends.py::validate_backends`, `code: agentkit/llm/provider_features.py`
- Tests: `test: tests/integration/test_retriever_contract.py::test_stale_or_altered_index_entries_never_reach_the_caller`,
  `test: tests/integration/test_azure_index_sync.py::test_a_failed_sync_leaves_the_index_behind_until_the_next_try`,
  `test: tests/unit/test_azure_common.py::test_the_default_setup_loads_no_azure_module`
