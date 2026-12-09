# Data retention

What Offer Copilot stores, for how long, and how it is deleted. It is written for the candidate who runs the tool
on their own data and for a deployer who runs it for someone else. `tests/unit/test_governance_docs.py` checks this
page against the code: every table the system creates has a row, no row names a table that does not exist, every
deletion path cites the test that proves it, a fixed period cites the code that sets it, and the audit catalogue
matches the actions the code writes.

## Settings

| Setting | Default | Effect |
|---|---|---|
| `setting: RETENTION_DAYS` | 0 (kept until deleted) | Finished runs (done, rejected, stopped, error) older than this many days are deleted with their events and checkpoints. A run that waits for a decision or is running is never swept. |
| `setting: AUDIT_RETENTION_DAYS` | 0 (kept until deleted) | Audit rows older than this many days are deleted (at least 1 when set). |
| `setting: RETENTION_SWEEP_HOURS` | 24 | How often the sweep runs; 0 turns it off (`POST /admin/retention` still runs it once). |

Each sweep also deletes offer uploads that no run uses once they are a day old, whatever the day settings say
(`code: app/services/retention.py::ORPHAN_UPLOAD_HOURS`, `code: app/services/retention.py::RetentionService.sweep`). With the defaults nothing else is deleted
automatically: a deployer who handles other people's data sets both day settings (risk R7 in the
[risk register](risk-register.md)).

On request, the candidate deletes:
- one run: `DELETE /runs/{id}` (refused while it executes), which also removes its events, its checkpoints and its
  uploaded offer if no other run uses it;
- the profile: `DELETE /profile` (documents, chunks, the knowledge graph and the files), or one document:
  `DELETE /profile/documents/{id}`.

Every deletion through the API or the sweep writes an audit row with counts, never content, except the writes
listed under [Not audited](#not-audited).

## Stores

| Store | Holds | Kept for | Deleted by | Proof |
|---|---|---|---|---|
| `table: runs` | The offer as given (URL or text, up to 60 000 characters), options, title, company, score, cost, the error text of a failed run | `setting: RETENTION_DAYS` after the run ends | The sweep; `DELETE /runs/{id}` | `test: tests/integration/test_audit.py::test_sweep_only_old_finished_runs`, `test: tests/integration/test_audit.py::test_delete_run_keeps_audit` |
| `table: run_events` | Each run's event log: steps, tool names with arguments cut to 120 characters, model calls with tokens and cost, guardrail events, the draft at approval (the streamed draft is never stored) | With its run | Cascade from `runs` | `test: tests/integration/test_api_uploads.py::test_run_from_an_uploaded_file` |
| `table: checkpoints` | The graph state per step: offer text, the profile CV, evidence, draft, feedback | With its run | `adelete_thread` on run deletion and in the sweep | `test: tests/integration/test_api_uploads.py::test_run_from_an_uploaded_file` |
| `table: checkpoint_blobs` | Large values of the graph state (as above) | With its run | As `checkpoints` | `test: tests/integration/test_api_uploads.py::test_run_from_an_uploaded_file` |
| `table: checkpoint_writes` | Pending writes of a step (as above) | With its run | As `checkpoints` | `test: tests/integration/test_api_uploads.py::test_run_from_an_uploaded_file` |
| `table: checkpoint_migrations` | LangGraph's schema version | For the life of the database | — | no personal data |
| `table: applications` | The tracker: CV and message as approved, the offer as extracted, notes, status history | Until deleted outside the system | No API path: the database | no deletion path (R8) |
| `table: audit_log` | Who did what and when: action, entity id, run id, trace id, principal, counts and statuses (never content) | `setting: AUDIT_RETENTION_DAYS` | The sweep through `prune_audit_log()` only (updates and other deletes are refused) | `test: tests/integration/test_audit.py::test_audit_log_is_append_only` |
| `table: uploads` | Offer files' metadata (name, size, checksum, purpose); the bytes are in the upload folder | `code: app/services/retention.py::ORPHAN_UPLOAD_HOURS` (a day) if no run uses it, else with its run | The sweep; `DELETE /runs/{id}` | `test: tests/integration/test_api_uploads.py::test_retention_sweep`, `test: tests/integration/test_api_uploads.py::test_a_shared_upload_survives_deleting_one_run` |
| `table: documents` | The profile's documents (name hashed in the audit log) and their text | Until deleted | `DELETE /profile`, `DELETE /profile/documents/{id}` | `test: tests/integration/test_api_profile.py::test_delete_profile`, `test: tests/integration/test_api_profile.py::test_profile_documents_lifecycle` |
| `table: chunks` | Chunks of the profile with embeddings | With their document | Cascade from `documents` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `table: kg_extractions` | Cached knowledge-graph extractions per chunk | With their document | Cascade from `documents` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `table: kg_entities` | Skills, employers, projects found in the profile, with their source chunks | Until the profile is deleted or rebuilt | `DELETE /profile`; a rebuild replaces them | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `table: kg_relations` | Relations between them, with their source chunks | As `kg_entities` | As `kg_entities` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `table: kg_communities` | Summaries of groups of entities | As `kg_entities` | As `kg_entities` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `table: kg_resolution_cache` | Cached decisions that two entity names are the same | As `kg_entities` | As `kg_entities` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `table: skill_taxonomy` | The seeded skill aliases | For the life of the database | — | no personal data |
| `table: kb_state` | The knowledge base's index version | For the life of the database | — | no personal data |
| `table: schema_migrations` | Names of the applied migrations | For the life of the database | — | no personal data |
| `table: legacy_ats_imports` | Import reports: file checksum, path, source (never a password), counts, rejected line numbers | Until deleted outside the system | No API path: the database | no deletion path (R8) |
| `table: legacy_ats_statuses` | The latest status per offer reference from the legacy ATS, with its position and recruiter note | Until deleted outside the system | No API path: the database | no deletion path (R8) |
| Upload folder (`setting: UPLOADS_DIR`) | The bytes of uploaded offer files | As `uploads` | With its `uploads` row (a file two rows share stays until the last goes) | `test: tests/integration/test_api_uploads.py::test_run_from_an_uploaded_file`, `test: tests/integration/test_api_uploads.py::test_a_shared_upload_survives_deleting_one_run` |
| Blob container (`setting: AZURE_STORAGE_CONTAINER`, with `setting: BLOB_STORE` azure) | The bytes of uploaded offer files, in place of the upload folder; blob names hold the content hash and the file name | As `uploads` | With its `uploads` row (a blob two rows share stays until the last goes); the account's blob soft delete keeps a deleted blob for its window (docs/azure.md) | `test: tests/integration/test_offer_uploads.py::test_the_retention_sweep_survives_failed_and_foreign_deletes`, `test: tests/unit/test_blob_contract.py::test_round_trip_and_delete_twice` |
| Search index (`setting: AZURE_SEARCH_INDEX`, with `setting: RETRIEVAL_BACKEND` azure_ai_search) | A copy of `chunks`: the profile's chunk text, headings and embeddings | As `chunks` | The sync after every ingest deletes the chunks Postgres no longer has; `DELETE /profile` and a document deletion re-index at once; a failed sync is retried by the next ingest or the sweep | `test: tests/integration/test_azure_index_sync.py::test_deleting_the_profile_drops_its_chunks_from_the_index`, `test: tests/integration/test_azure_index_sync.py::test_a_failed_sync_leaves_the_index_behind_until_the_next_try` |
| Document Intelligence (`setting: AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT`) | PDF and DOCX files sent for analysis (offers and profile documents; with `builtin` first, only scans) and the analysis results | Decided outside the system (Microsoft's terms for the service, docs/azure.md) | Microsoft | no deletion path (R8) |
| Profile folder (`setting: PROFILE_DIR`) | The candidate's own profile documents | Until deleted | `DELETE /profile`, `DELETE /profile/documents/{id}` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| MCP caches (process memory, or Redis with `setting: REDIS_URL`) | Profile search results (per index version) and fetched offer pages up to 256 KB | `setting: PROFILE_CACHE_TTL_S`, `setting: OFFER_CACHE_TTL_S` | Expiry; a profile change moves the index version on | `test: tests/integration/test_mcp_cache.py::test_a_deleted_profile_leaves_the_cache_without_another_call` |
| Parsed uploads (process memory of `mcp-offers`) | The text parsed from recently uploaded offer files, keyed by a hash of the bytes | At most `code: mcp_servers/offers/service.py::PARSED_TTL_S` seconds (an hour), and the `code: mcp_servers/offers/service.py::PARSED_CACHE_SIZE` most recent files | Expiry; eviction; restart | `test: tests/unit/test_offers.py::test_a_parsed_upload_is_reused_for_a_while` |
| Embedding cache (process memory of the profile MCP server) | Embeddings of recent profile search queries, with the query text | Until newer queries push them out (`code: agentkit/llm/embeddings.py::CachedQueryEmbedder`) or the process restarts | Eviction; restart | `test: tests/unit/test_cache.py::test_query_embeddings_are_computed_once` |
| Rate-limit counters (process memory or Redis) | Request counts per API key and, for failed sign-ins, per client address | The minute they count; in memory until the first request after it (`code: app/api/ratelimit.py::MemoryLimiter.hit`), in Redis `code: app/api/ratelimit.py::REDIS_GRACE_S` second more | Dropped when the next minute starts; Redis expiry | `test: tests/unit/test_api_auth.py::test_the_memory_limiter_forgets_finished_windows`, `test: tests/unit/test_api_auth.py::test_redis_limiter_counts_and_fails_open` |
| Traces (OTLP, Langfuse) | Spans with ids, token counts, cost, prompt versions, guardrail events, an exception's type and its message cut to 300 characters without the stack (`code: agentkit/tracing/tracer.py::span`); human decisions as scores | Decided outside the system (the tracing backend's retention) | The tracing backend | no deletion path (R8) |
| Logs (stderr, JSON, uvicorn's own included) | Events of the API and the MCP servers: tool names, timings and the size of each argument (`code: agentkit/mcp/gateway.py::_shape`), run ids, warnings, an exception's stack with its message cut to 300 characters (`code: agentkit/tracing/logging.py::exception_text`), and the API's access log (client address, method, path with query, status); never prompts, completions or keys | Decided outside the system (whatever collects the containers' output) | The log collector | no deletion path (R8) |
| Browser (the web UI's local storage) | The API key the candidate entered | Until the candidate clears it ("Remove stored key" in the key dialog, or the browser's site data) | The candidate | `test: web/src/lib/api.test.ts::keeps the key in this browser and forgets it on request` |
| Container image | The code, configuration, prompts and the built web UI; never `.env`, the profile or upload folders, private evaluation cases or results (`.dockerignore`) | Until the registry deletes it | The registry's own retention | `test: tests/unit/test_ci_security.py::test_the_image_leaves_personal_data_out` |
| Private evaluation folders (`evals/golden/private/`, `evals/results/private/`) | The candidate's real offers and the results of runs on them | Until deleted by hand | The candidate; git-ignored, never committed or uploaded by CI | `test: tests/unit/test_golden_set.py::test_private_results_are_saved_apart_and_kept_out_of_git` |

Model providers keep prompts and completions on their own terms, outside these stores. With
`setting: MODEL_PROVIDERS` azure every model call goes to the client's Microsoft Foundry resource; docs/azure.md says
what Microsoft keeps and what still leaves the tenant.

## Audit log

`audit_log` records every tracker change, every human decision and every deletion (constitution). A row holds the
action, the entity and its id, the run id, the trace id, the principal (`key:<name>`, `local`, `admin`) and flat
details: counts, statuses, field names, at most 200 characters a value and 2 KB a row. It never holds the offer, the
CV, the message or a document's name (`code: app/audit.py::AuditEntry`). Rows cannot be updated; they are deleted
only by `prune_audit_log()` after `setting: AUDIT_RETENTION_DAYS` (`code: db/migrations/004_v3.sql`). The trail is
readable at `GET /audit` (newest first).

| Action | Written by | Proof |
|---|---|---|
| `audit: run.created` | `code: app/services/runs.py::RunManager.create` | `test: tests/integration/test_api_e2e.py::test_full_flow_over_http` |
| `audit: run.decision` | `code: app/services/runs.py::RunManager.resume` | `test: tests/integration/test_api_e2e.py::test_full_flow_over_http` |
| `audit: run.retried` | `code: app/services/runs.py::RunManager.retry` | `test: tests/integration/test_api_e2e.py::test_a_failed_run_is_retried_from_its_checkpoint_and_audited` |
| `audit: run.deleted` | `code: app/retention.py::delete_run` | `test: tests/integration/test_audit.py::test_delete_run_keeps_audit` |
| `audit: application.created` | `code: mcp_servers/tracker/service.py::TrackerService.save` | `test: tests/integration/test_tracker.py::test_tracker_changes_are_audited` |
| `audit: application.updated` | `code: mcp_servers/tracker/service.py::TrackerService.save` | `test: tests/integration/test_tracker.py::test_tracker_changes_are_audited` |
| `audit: application.status_changed` | `code: mcp_servers/tracker/service.py::TrackerService.update_status` | `test: tests/integration/test_tracker.py::test_tracker_changes_are_audited` |
| `audit: upload.created` | `code: app/services/uploads.py::UploadService.save` | `test: tests/integration/test_api_uploads.py::test_upload_offer_files` |
| `audit: upload.deleted` | `code: app/services/uploads.py::UploadService.delete_if_unused` | `test: tests/integration/test_api_uploads.py::test_run_from_an_uploaded_file` |
| `audit: profile.document_added` | `code: app/services/profile.py::ProfileService.add_document` | `test: tests/integration/test_api_profile.py::test_profile_documents_lifecycle` |
| `audit: profile.document_replaced` | `code: app/services/profile.py::ProfileService.add_document` | `test: tests/integration/test_api_profile.py::test_profile_documents_lifecycle` |
| `audit: profile.document_deleted` | `code: app/services/profile.py::ProfileService.delete_document` | `test: tests/integration/test_api_profile.py::test_profile_documents_lifecycle` |
| `audit: profile.deleted` | `code: app/services/profile.py::ProfileService.delete_profile` | `test: tests/integration/test_api_profile.py::test_delete_profile` |
| `audit: legacy_ats.imported` | `code: mcp_servers/legacy_ats/service.py::LegacyAtsService.import_csv` | `test: tests/integration/test_legacy_ats.py::test_import_is_idempotent_and_audited` |

### Not audited
Writes that leave no audit row, each recorded as a risk:
- Run progress (status changes, events, checkpoints): recorded in `run_events` and traces instead; the decisions
  that matter are audited (R7).
- A profile re-index (`POST /admin/rebuild-index`, or the one the API starts after a document change): it brings
  `documents` and `chunks` in line with the files in the profile folder and replaces the knowledge graph, without an
  audit row of its own; the document changes made through the API are audited, a file put into the folder by hand
  is not (R8).
- Audit pruning itself: `prune_audit_log()` deletes rows without writing one (R7).
- Legacy ATS status rows: the import that writes them is audited with counts (R8).
- The command-line tools run by hand on the database: `scripts/ingest.py` replaces profile documents and chunks, and
  `scripts/build_graph.py` replaces the knowledge graph, without an audit row; the API and the MCP servers never
  call them (R7).
