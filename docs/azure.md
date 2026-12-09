# Running Offer Copilot on Azure

Offer Copilot can keep a client's data in their Azure tenant. There are four adapters, each switched on its own, and
none is on by default:

| Need | Default | On Azure | Switch |
|---|---|---|---|
| Models | Anthropic, OpenAI, Google, OpenRouter, Ollama | Microsoft Foundry: deployments behind the OpenAI v1 endpoint | `setting: MODEL_PROFILE` azure, with `setting: MODEL_PROVIDERS` azure |
| Uploaded offer files | the upload folder | a Blob Storage container | `setting: BLOB_STORE` azure |
| Reading PDF and DOCX files | pypdf and python-docx | Document Intelligence, `prebuilt-layout` (OCR for scans) | `setting: DOCUMENT_PARSERS` |
| Profile search | Postgres: pgvector + full text | Azure AI Search: one hybrid query | `setting: RETRIEVAL_BACKEND` azure_ai_search |

Postgres stays the system of record: runs, the tracker, the audit log, the knowledge graph and every chunk with its
`chunk_id`. The search index is a copy of the `chunks` table that the app rebuilds. Search hits are read back from
Postgres before anyone sees them, so a stale or altered index entry never reaches a prompt
(`test: tests/integration/test_retriever_contract.py::test_stale_or_altered_index_entries_never_reach_the_caller`).
The decision and its alternatives are in [ADR 0019](adr/0019-azure-adapters.md); the feature spec is
`specs/015-azure-adapters/`.

Without a key, every adapter signs in with Microsoft Entra ID through `DefaultAzureCredential`. That is workload
identity on AKS, a managed identity on a VM, and `az login` on a laptop. In a deployment, pin the chain to one
credential with `AZURE_TOKEN_CREDENTIALS`, so that neither developer credentials nor the node's managed identity are
ever tried. The chart sets `WorkloadIdentityCredential` in the pods that have an identity and
`EnvironmentCredential` in the others
(`test: tests/unit/test_helm_chart.py::test_the_backend_settings_follow_the_azure_switches`).

## What goes where

With every switch on, `MODEL_PROVIDERS=azure`, and tracing to a backend inside the tenant (or off):

| Data | Where it goes | Notes |
|---|---|---|
| Runs, tracker, audit, graph, chunks, uploads' metadata | Postgres (`setting: DATABASE_URL`) | Azure Database for PostgreSQL or any Postgres 16 with pgvector |
| Prompts: the offer (inside `<untrusted_offer>`), profile evidence, drafts | Foundry, `setting: AZURE_AI_ENDPOINT` | No pseudonymisation for this provider (`config: config/guardrails.yaml#pii.skip_providers`): the data stays in the tenant. The `azure` profile has no fallback to another provider (`config: config/models.yaml#profiles.azure`). |
| Bytes of uploaded offers | the Blob container, `setting: AZURE_STORAGE_CONTAINER` | Named `<content hash>/<file name>` (`code: retrieval/blobs.py::blob_key`): identical uploads share a blob, and the file name is visible to whoever can list the container |
| PDF and DOCX files to parse: offers and profile documents | Document Intelligence, `setting: AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` | Markdown and plain text never go (`test: tests/unit/test_parser_contract.py::test_markdown_and_text_never_reach_azure`). With `builtin` first, only files without a text layer go (`test: tests/unit/test_parser_contract.py::test_builtin_first_sends_only_scans_to_azure`). |
| Profile chunks: text, heading, embedding, embedding model name | the search index, `setting: AZURE_SEARCH_INDEX` | Embeddings are computed in the pod (fastembed, `code: agentkit/llm/embeddings.py::get_embedder`); no text goes to an embedding service |
| Secrets | Key Vault, read by the External Secrets Operator | Never in values, env literals or images |

What still leaves the tenant:
- the pages `mcp-offers` fetches: job boards on `setting: OFFERS_ALLOWED_DOMAINS`, only when a run is given a URL;
- traces, if `TRACING_EXPORTER` points outside (Langfuse Cloud, say): ids, token counts, costs, prompt
  versions, guardrail events and cut exception messages (docs/governance/data-retention.md, "Traces");
- any model call when `setting: MODEL_PROVIDERS` is not set to azure. The app refuses to start when the configured
  profile uses another provider while MODEL_PROVIDERS excludes it
  (`test: tests/unit/test_azure_models.py::test_start_up_refuses_a_default_configuration_outside_the_allowed_providers`).

What Microsoft keeps, by its own terms (check them for your contract; they change):
- **Document Intelligence** stores the submitted file and the analysis result for 24 hours after the request, in the
  resource's region, and uses them for nothing else
  ([data, privacy and security](https://learn.microsoft.com/azure/foundry/responsible-ai/document-intelligence/data-privacy-security)).
- **Foundry models**: prompts and completions are not stored by default. Abuse monitoring may keep the ones selected
  for human review, in the resource's geography. The current documentation gives no period for that. If this matters
  to the client, get the period in writing from Microsoft, or apply for modified abuse monitoring.

## Resources

| Resource | For | Settings and values | Notes |
|---|---|---|---|
| AKS with the OIDC issuer and workload identity | the pods | `deploy/helm/offer-copilot/values-azure.yaml` | The application routing add-on serves the ingress (`webapprouting.kubernetes.azure.com`); the Blob CSI driver mounts the profile |
| Azure Container Registry | the image | `image.repository` | Build with `--build-arg EXTRAS=azure` (the Azure SDKs) and `PRELOAD_EMBEDDINGS=1` (`embeddings.preloaded`) |
| Azure Database for PostgreSQL, flexible server | the database | `setting: DATABASE_URL`, `networkPolicy.egress.databaseCidr` | Private access in a delegated subnet; allow the `VECTOR` extension on the server |
| Microsoft Foundry resource | models | `azure.models.endpoint` | Deployments named like the catalog: `gpt-5.4-mini`, `gpt-5.4`, `gpt-5.5` (`config: config/models.yaml#profiles.azure`) |
| Storage account | uploads and the profile | `azure.blob.accountUrl`, `azure.blob.container` | One container for uploads, one for the profile volume; turn off shared-key access once Entra ID works |
| Azure AI Search | profile search | `azure.search.endpoint`, `azure.search.index` | Set API access control to role-based only. The app creates the index; use one index per environment |
| Document Intelligence | parsing | `azure.documentIntelligence.endpoint` | A single-service resource with a custom subdomain: Entra ID does not work on the regional endpoint |
| Key Vault, RBAC permission model | secrets | `externalSecrets.azure.vaultUrl` | Secret names are the key with `_` as `-` after `externalSecrets.prefix`: `offer-copilot-DATABASE-URL` |
| Four user-assigned managed identities | sign-in | the client-id annotations below | Each has a federated credential for its Kubernetes service account (`system:serviceaccount:<namespace>:<account>`) |

## Identities and roles

Each pod that calls Azure runs as its own service account, mapped to its own managed identity. Only the API,
`mcp-offers` and `mcp-profile-kb` carry the `azure.workload.identity/use` label, and only when their service is on
(`test: tests/unit/test_helm_chart.py::test_workload_identity_labels_only_the_pods_that_call_azure`).

| Service account | Client id goes in | Runs | Roles (scope) |
|---|---|---|---|
| `offer-copilot` | `serviceAccount.annotations` | the API, which also runs every ingest, every index sync and the retention sweep | Cognitive Services OpenAI User (the Foundry resource); Storage Blob Data Contributor (the uploads container); Cognitive Services User (Document Intelligence); Search Service Contributor and Search Index Data Contributor (the search service) |
| `offer-copilot-mcp-offers` | `serviceAccount.offers.annotations` | `mcp-offers` | Storage Blob Data Reader (the uploads container); Cognitive Services User (Document Intelligence) |
| `offer-copilot-mcp-profile-kb` | `serviceAccount.profileKb.annotations` | `mcp-profile-kb` | Search Index Data Reader (the search service) |
| `offer-copilot-secrets` | `externalSecrets.serviceAccount.annotations` | no pod; the SecretStore signs in as it | Key Vault Secrets User (the vault) |
| `offer-copilot-internal` | none | every other pod | nothing on Azure |

The names follow the release name. The API's identity creates the index, so it needs Search Service Contributor.
That role can also read the service's admin keys, which is one more reason to set the service to role-based access
only: then the keys do not work. The profile volume mounts with the Blob CSI driver's identity, which needs Storage
Blob Data Contributor on the profile container. Role assignments can take up to 10 minutes to apply.

## Settings

Every setting is optional; a backend that is switched on refuses to start without its endpoint and names the
missing setting (`test: tests/unit/test_azure_common.py::test_the_api_stops_at_start_up_naming_the_missing_setting`).
Keys are secrets: in Key Vault, never in values (`test: tests/unit/test_helm_chart.py::test_no_value_and_no_env_holds_an_azure_key`).

| Setting | Chart value | Meaning |
|---|---|---|
| `setting: AZURE_AI_ENDPOINT` | `azure.models.endpoint` | `https://<resource>.openai.azure.com/openai/v1/`; the chart then sets MODEL_PROVIDERS=azure. Required: the azure provider has no default, and an endpoint that is not https on `*.openai.azure.com`, `*.services.ai.azure.com` or `*.cognitiveservices.azure.com` is refused before any call (`test: tests/unit/test_azure_models.py::test_azure_never_falls_back_to_a_default_or_foreign_endpoint`) |
| `setting: AZURE_AI_API_KEY` | none | A key instead of Entra ID |
| `setting: MODEL_PROVIDERS` | derived | Comma-separated providers a model may come from; empty means any |
| `setting: BLOB_STORE` | `azure.blob.enabled` | `local` or `azure` |
| `setting: AZURE_STORAGE_ACCOUNT_URL` | `azure.blob.accountUrl` | `https://<account>.blob.core.windows.net` |
| `setting: AZURE_STORAGE_CONTAINER` | `azure.blob.container` | The uploads container |
| `setting: AZURE_STORAGE_CONNECTION_STRING` | none | An account key instead of Entra ID |
| `setting: RETRIEVAL_BACKEND` | `azure.search.enabled` | Overrides `config: config/retrieval.yaml#backend` |
| `setting: AZURE_SEARCH_ENDPOINT` | `azure.search.endpoint` | `https://<service>.search.windows.net` |
| `setting: AZURE_SEARCH_INDEX` | `azure.search.index` | Overrides `config: config/retrieval.yaml#azure_ai_search.index`. Required by the chart. Give it a name of its own: an existing index with other fields is never deleted, the sync fails instead (`test: tests/integration/test_azure_index_sync.py::test_an_index_with_other_fields_is_never_deleted`) |
| `setting: AZURE_SEARCH_API_KEY` | none | A key instead of Entra ID |
| `setting: DOCUMENT_PARSERS` | `azure.documentIntelligence.enabled` | Overrides `config: config/retrieval.yaml#parsers.prefer`; the chart sets `builtin,azure_document_intelligence` |
| `setting: AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT` | `azure.documentIntelligence.endpoint` | The custom-subdomain endpoint |
| `setting: AZURE_DOCUMENT_INTELLIGENCE_KEY` | none | A key instead of Entra ID |
| `setting: AZURE_TIMEOUT_S` | none | One request to an Azure service (default 30 s) |
| `AZURE_TOKEN_CREDENTIALS` | derived from `azure.workloadIdentity.enabled` | Read by azure-identity: the one credential `DefaultAzureCredential` may use. Leave it unset on a laptop |

`.env.example` lists them all. Locally, `uv sync --extra azure` installs the SDKs; with compose, set `EXTRAS=azure`.

## On AKS

```bash
helm upgrade --install offer-copilot deploy/helm/offer-copilot \
  -f deploy/helm/offer-copilot/values-azure.yaml --set image.tag=<tag> -n copilot
```

`deploy/helm/offer-copilot/values-azure.yaml` shows the shape with example names and zero GUIDs: put your endpoints
and client ids there. The chart derives every backend switch from the `azure.*` values, so they cannot disagree.
`make helm-check` lints and validates this overlay with the others.

- **Workload Identity tokens.** The chart turns off the Kubernetes API token in every pod. The Workload Identity
  webhook still projects a token into the three labelled pods: it is for the exchange with Microsoft Entra ID
  (audience `api://AzureADTokenExchange`), not for the Kubernetes API. Unlabelled pods get none.
- **Egress.** `mcp-profile-kb` gets HTTPS egress (Azure AI Search and Microsoft Entra ID) while
  `azure.search.enabled` is on; otherwise its network policy allows DNS and the database, plus the embedding model's
  first download unless `embeddings.preloaded` is set
  (`test: tests/unit/test_helm_chart.py::test_mcp_profile_kb_may_reach_azure_ai_search_over_https`).
  A Kubernetes NetworkPolicy cannot name hosts, so that rule allows port 443 to any address. This is a residual
  risk: a compromised profile-kb pod could send the profile anywhere over HTTPS. To close it, use private endpoints
  for AI Search and put their subnet in the rule, or use an FQDN policy (Cilium on AKS, or Azure Firewall) for
  `*.search.windows.net` and `login.microsoftonline.com`.
- **Profile files.** Create a PersistentVolume from the Blob CSI driver (BlobFuse2, workload identity, no account
  key) and a claim named like `persistence.pvc.existingClaim`. Follow Microsoft's
  [Blob storage volumes for AKS](https://learn.microsoft.com/azure/aks/create-volume-azure-blob-storage) guide; it is
  the AKS counterpart of GCS FUSE on GKE (docs/deploy.md). With `azure.blob.enabled`, uploads do not use this volume.
- **The evals CronJob has no Azure identity.** It runs its own database, so it keeps the local blob store, Postgres
  search and the built-in parsers: it never syncs into, or deletes from, the deployment's index or container
  (`test: tests/unit/test_helm_chart.py::test_the_evals_job_keeps_local_backends_and_no_identity`). With an
  `azure.models.endpoint` it must run the `azure` profile (`evals.profile`) with `AZURE_AI_API_KEY` in
  `evals.providerKeys`, the job's own keys, and in `externalSecrets.keys`; the chart refuses to render otherwise.
  The key never goes to the app pods: with a workload identity, the chart refuses it in `secrets.providerKeys`,
  because there the API would call Foundry with the key instead of Entra ID.
- **Not verified against a real tenant here.** The chart renders and validates offline, and `tests/live/` holds one
  real call per adapter (`uv run pytest -m live tests/live/test_azure_live.py`).

## Costs and limits

- **Models**: per token, at the dated prices in `config/models.yaml`. `setting: MAX_COST_PER_RUN_USD` stops a run
  that goes past it.
- **Document Intelligence**: per page analysed. The parser asks for at most
  `code: retrieval/parsers.py::MAX_PDF_PAGES` pages (200) and waits
  `code: retrieval/azure/parser.py::ANALYSIS_TIMEOUT_S` seconds (60), then the next parser takes over. Uploads stop
  at `setting: UPLOAD_MAX_BYTES`. With `builtin` first, a PDF with a text layer costs nothing. Every profile ingest
  reads each PDF and DOCX again, so with `azure_document_intelligence` first, each ingest pays for every page; the
  chart keeps `builtin` first. `mcp-offers` reuses a parsed upload for an hour
  (`code: mcp_servers/offers/service.py::PARSED_TTL_S`), so a second run on the same file costs nothing. Pages
  analysed are not counted in `setting: MAX_COST_PER_RUN_USD`.
- **Switching parsers** changes the text of the files the new parser reads: the next ingest re-chunks and re-embeds
  them (`test: tests/unit/test_parser_contract.py::test_switching_parsers_re_reads_an_unchanged_file`), and the
  next graph build (`scripts/build_graph.py`) extracts their new chunks.
- **AI Search**: a fixed monthly price per tier, replica and partition. One profile is a few hundred chunks, so the
  free tier is enough for a demo. Use one search service per environment: the index name keeps environments apart,
  but the API's identity can manage every index on its service. Every sync uploads every chunk again, in batches of at most
  `code: retrieval/azure/search.py::BATCH` (the service's limit is 1000 documents or 16 MB per request). A query that
  takes longer than `code: retrieval/azure/search.py::SEARCH_TIMEOUT_S` seconds, or fails, is answered by Postgres
  (`test: tests/integration/test_retriever_contract.py::test_postgres_answers_when_the_service_fails`).
- **Blob Storage**: capacity and transactions. Soft-deleted data is billed like live data.

## Retention

How long the Azure stores keep data is also in docs/governance/data-retention.md.

- **Uploads.** A blob is deleted with its `uploads` row: by `DELETE /runs/{id}` or the retention sweep. Blob soft
  delete keeps a deleted blob for its retention window, which you set on the account (1 to 365 days). Seven days is
  a reasonable default. Leave versioning off: a name starts with the content's hash, so an overwrite never holds
  anything new, and versions would only keep deleted files longer.
  A lifecycle rule is only a backstop and must be longer than `setting: RETENTION_DAYS`, or it removes files that
  runs still use.
- **Search index.** Every ingest syncs it: chunks Postgres no longer has are deleted from the index
  (`test: tests/integration/test_azure_index_sync.py::test_keys_postgres_no_longer_has_leave_the_index`).
  `DELETE /profile` re-indexes at once, so the profile's text leaves the index then
  (`test: tests/integration/test_azure_index_sync.py::test_deleting_the_profile_drops_its_chunks_from_the_index`).
  A sync that fails leaves the index behind: `/health` says so, and the next ingest or retention sweep tries again
  (`test: tests/integration/test_azure_index_sync.py::test_a_failed_sync_leaves_the_index_behind_until_the_next_try`).
  Only writes to documents and chunks put the index behind; a graph build does not
  (`test: tests/integration/test_azure_index_sync.py::test_a_graph_build_after_the_sync_leaves_the_index_in_step`).
  The index holds chunk text, but the app only ever reads ids from it: `heading`, `text` and `embedding` are not
  retrievable, and every hit is read back from Postgres.
- **Document Intelligence and Foundry** keep data on Microsoft's terms (see above).
- **Key Vault**: turn on purge protection; a deleted secret stays recoverable for the vault's retention period.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Start-up stops: "… needs the Azure SDKs: install the Azure extra" | The image was built without the extra | Build with `--build-arg EXTRAS=azure` |
| Start-up stops naming a setting ("… needs AZURE_SEARCH_ENDPOINT") | A backend is on without its endpoint | Set the value the message names |
| Start-up stops: "Microsoft Entra ID needs the Document Intelligence resource's custom-subdomain endpoint" | A regional `*.api.cognitive.microsoft.com` endpoint | Give the resource a custom subdomain and use `https://<name>.cognitiveservices.azure.com/` |
| Logs show `HttpResponseError (HTTP 401)` or `(HTTP 403)` | A missing role, a role not applied yet, a wrong client id, or a federated credential for another service account | Check the table under "Identities and roles"; wait 10 minutes after an assignment |
| `/health` shows `knowledge_base.search_index` as `behind` | The last sync failed ("search index not synced" in the logs) | Fix the cause; `POST /admin/rebuild-index` or the next sweep syncs again |
| "azure ai search failed, postgres answers" in the logs | The search service failed or timed out | Search keeps working on Postgres; check the error type and status in the log line |
| "search index returned chunks postgres does not have" in the logs | The index is behind or holds another copy's chunks | Postgres answers when too few hits remain; `POST /admin/rebuild-index` syncs it |
| "search index behind, postgres answers" in the logs | The index answered short while it is behind (recreated and not refilled, a failed upload) | Search keeps working on Postgres (`test: tests/integration/test_retriever_contract.py::test_an_empty_index_hands_over_to_postgres_while_it_is_behind`); the next sync fills it |
| The sync fails: "index … has other fields: it is not this app's index" | `AZURE_SEARCH_INDEX` names an index another app uses | Set a name of its own; the app never deletes that index |
| The sync fails: "another sync held the lock" | A sync ran longer than the wait (a large profile, a slow service) | The next ingest or sweep tries again; check the other sync's log line |
| An upload answers 503 with `Retry-After` | Blob Storage is unreachable | Retry later; the log names the error type and status, never the service's text |
| "document analysis is unavailable right now" | Document Intelligence failed or timed out | Files with a text layer still parse; paste the text of a scan |
| "document analysis is not set up for this app" | Document Intelligence answered 401 (a wrong key, no identity), 403 (a missing role, a network rule, the free tier's quota) or 404 (a wrong endpoint) | See "Identities and roles"; the warning in the log names the error type and status |
| Start-up warns that "AZURE_AI_ENDPOINT is not set" or "must be an https URL on …" | No endpoint, or one that is not an Azure host | Set `https://<resource>.openai.azure.com/openai/v1/` |
| A pod signs in as someone's `az login`, or as the node's identity | `DefaultAzureCredential` tried every credential | Set `AZURE_TOKEN_CREDENTIALS` to one credential (the chart does, per pod) |
