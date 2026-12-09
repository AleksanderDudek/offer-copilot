# Decisions

Choices made while building that the spec leaves open or that deliberately deviate from it.
Newest last. Each entry: what, why.

1. **Postgres on host port 5433, bound to 127.0.0.1.** Avoids clashing with a local Postgres on 5432;
   nothing in the stack listens on public interfaces by default.
2. **Real profile is git-ignored; a fictional demo profile lives in `data/profile.example/`.** Ingest uses
   `data/profile/` when it has `*.md` files and falls back to the example otherwise, so a fresh clone works.
3. **Dimensionless `vector` column, exact search, no ANN index.** One person's profile is hundreds of chunks;
   an exact scan is milliseconds and lets the embedding model change without a schema migration. Rows carry
   `embedding_model`, and queries filter on it, so stale vectors are never compared with new ones.
4. **Deterministic chunk ids** (uuid5 of path + chunk hash): unchanged chunks keep their id across re-ingests,
   so graph provenance and the per-chunk extraction cache survive edits elsewhere in the document.
5. **Provenance is a database constraint**, not just a convention: entities and relations without
   `evidence_chunk_ids` cannot be inserted. Relations derived from the taxonomy or embedding similarity carry
   `origin` and the evidence of the two grounded entities they connect.
6. **Overall match score is computed, not generated.** The model scores each requirement; the headline number is
   a weighted average (nice-to-have = 0.3, transferable capped at 60, missing at 0), so it is stable and explainable.
7. **Tracker de-duplicates by offer fingerprint** (normalised URL, or title+company for pasted text): approving the
   same offer twice updates the entry instead of creating a second one.
8. **Default task routing differs from the spec's example.** Supervisor runs on Haiku (it only classifies an
   ambiguous input, rarely), matching and writing on Sonnet, the judge on Opus. The spec routed the supervisor
   to Opus; a classification call does not need it. The judge must differ from the writer (spec §10), so it is
   the stronger model rather than the weaker one.
9. **`temperature` and `effort` are capabilities.** Claude 5.5 models reject `temperature` (HTTP 400) and take
   `output_config.effort` instead. The YAML keeps `temperature` per task (local and other providers use it), and
   the router sends each parameter only to models whose catalog entry lists the capability.
10. **`requires` reflects what the code needs.** `offer_extraction` calls its MCP tools deterministically (a URL is
    always fetched, then parsed), so it requires only `structured_output`; `matching` runs a bounded tool loop,
    so it requires `tools`.
11. **Fallback is walked explicitly, not only via `.with_fallbacks`.** `get_runnable` exposes the LangChain form,
    but task helpers iterate candidates themselves so the `UsageRecord` names the model that actually answered,
    refusals (HTTP 200) also trigger fallback, and discarded paid attempts are still billed (`ok: false`).
12. **An override replaces the task's fallbacks.** `model_overrides`/`MODEL__X` mean "use exactly this"; otherwise
    a failing model in `model_matrix` would be silently replaced by a fallback. Fallbacks can be given inline:
    `ollama:x|anthropic:claude-haiku-5-5`.
13. **Per-run cost budget** (`MAX_COST_PER_RUN_USD`, default $1.50): checked before every model call, so a loop or
    a misconfigured profile cannot burn money unattended.
14. **Writer output is tagged text, not JSON** (`<cv>…</cv><message>…</message>`). Markdown inside JSON strings is
    fragile on small models; `writing` therefore requires no capability, as the spec intended.
15. **SSRF guard on top of the allowlist.** The allowlist is re-checked on every redirect hop (an allowed board
    redirecting to `169.254.169.254` is refused) and hosts must resolve to public addresses. Pasting the offer text
    is always possible for sites outside the allowlist.
16. **Two extractors.** The LLM extractor is the spec's path; the deterministic rules extractor (markdown
    conventions + taxonomy) lets the whole system - including GraphRAG - run without any API key, and is the
    baseline in evals. `--extractor auto` tries the LLM first and falls back for that build, with a note.
17. **LLM extraction is augmented with taxonomy mentions.** A skill named in a chunk always becomes an entity
    grounded in that chunk, even if the model skipped it: cheap, deterministic recall for the part matching
    depends on most.
18. **Distinct taxonomy skills are never merged by similarity** (LangChain vs LangGraph embed close together but are
    different skills; their relation is SUBSKILL_OF, which is what makes LangGraph "transferable").
19. **Evidence walks follow evidence edges only.** Similarity and taxonomy edges are used for the first,
    explicitly labelled hop of a *transferable* match, never mid-walk: Kubernetes -RELATED_TO- Docker -USED_IN- X
    must not present X as Kubernetes experience.
20. **A more specific skill satisfies a general requirement directly** (offer: "Cloud", profile: AWS), while a
    more general or sibling skill is *transferable* (offer: LangGraph, profile: LangChain; offer: Qdrant,
    profile: pgvector).
21. **When the graph says `none`, plain text similarity is not offered as evidence** for that requirement; it
    would invite the matcher to over-claim.
22. **Workflow first, agent where it pays.** Retrieval per requirement is deterministic (every requirement is
    always checked, in parallel). The model gets tools only in a bounded research loop (≤ 2 rounds, ≤ 3 calls each)
    and only for requirements retrieval found nothing for. Cheaper, testable, and still agentic where judgement helps.
23. **Short evidence labels (E1, E2 …) instead of UUIDs** in prompts; every label a model returns is validated and
    mapped back. A direct/transferable verdict without valid evidence is downgraded to missing (or given the
    retrieval evidence that agrees with it).
24. **Human approval has three outcomes**, not two: approve (optionally with edits), reject, or request changes
    with free-text feedback that goes to the writer and through review again (max 3 per run). The spec's
    `{approved, edits}` payload is still accepted.
25. **The matcher never sees the raw offer text**, only the extracted requirements: one less place where
    instructions hidden in an offer could act.
26. **Expected failures end the run cleanly** (`UserFacingError`/tool errors → `state.error` → END) with a message the
    user can act on ("domain not on the allowlist — paste the text instead"); unexpected ones surface as `error`
    events and keep the last checkpoint.
27. **An SSE stream ends when the run comes to rest** (awaiting approval / done / error); the client opens a new one
    after resuming, from the last sequence number. Streams are finite, replayable from Postgres, and testable.
28. **Every MCP session has an owner task.** anyio cancel scopes must be exited in the task that entered them;
    request handlers and test fixtures run in other tasks, so they only use the session and signal reconnects.
29. **Runs interrupted by a restart become "error, retryable"**, and `POST /runs/{id}/retry` continues from the last
    checkpoint instead of starting over (and paying again).
30. **The UI never renders HTML strings.** Offer text and model output are untrusted; the page builds DOM nodes
    (including the markdown preview), so there is nothing to sanitise.
31. **Compose has a bootstrap job.** `docker compose up` ends with a working system: migrations, profile ingest and
    the knowledge graph run once before the MCP servers and the API start. Without a key the graph is built by the
    rules extractor, so the UI and retrieval work immediately.
32. **One image, several commands.** API, the three MCP servers and the bootstrap job share one image; only the
    bootstrap service builds it, the others reference it (parallel builds of one tag race in compose).
33. **Runs are refused, not failed, when no model is usable.** A missing key for every candidate of a run task is a
    422 at `POST /runs` with the fix spelled out; a key that exists but fails (e.g. no credit) still falls back and
    ends as a retryable error.
34. **Only `UserFacingError` ends a run "cleanly".** Tool and transport failures propagate, so the run fails
    *retryably* with its checkpoint intact (e.g. the tracker is briefly down while you approve: Retry re-runs the
    approval with your edits). Expected offer-fetch problems are translated into user-facing errors by the analyst.
35. **Run cost is the budget's spend, not the sum of state usage.** A node that fails after paying for calls returns no
    usage to the state; the budget saw every call, so `runs.cost_usd` and retries stay honest.
36. **MCP reconnects are coalesced** (lock + session generation): five concurrent calls hitting one broken session
    trigger one reconnect, and MCP protocol errors never trigger a reconnect at all.
37. **Fetch checks the connected peer address**, closing the DNS-rebinding gap between the resolver check and httpx's
    own resolution; the whole fetch (redirects included) has one deadline.
38. **MCP over HTTP uses one shared bearer token, not OAuth.** The servers are called service-to-service by one
    client inside one deployment; `MCP_AUTH_TOKEN` (constant-time compare) plus a Host allow-list
    (`MCP_ALLOWED_HOSTS`) is enough there. The SDK's resource-server mode (`AuthSettings` + `TokenVerifier`) is the
    path once a server is exposed to third-party clients.
39. **`parse_offer` became `parse_document`** (HTML or an uploaded file by `file_ref`); the old name stays as a
    deprecated alias until v4 (docs/mcp-standards.md, versioning).
40. **The run graph does not call `legacy_ats`.** It is a tool server for agents (Claude Code, MCP clients); wiring
    employer statuses into the tracker is a later, opt-in feature.
41. **Local mode instead of "no auth".** Without `API_KEYS` the API serves only clients on `LOCAL_NETWORKS` that call
    it by a `LOCAL_HOSTS` name. The Host check stops DNS rebinding; changes (POST/PATCH/DELETE) are refused when
    `Origin` is not local or `Sec-Fetch-Site` says another site sent them — a web page can post a "simple"
    multipart form to 127.0.0.1 without any CORS preflight. Forwarded client addresses must be local and `Via`
    ends local mode: behind a proxy every request looks local, so anything exposed needs API keys. Compose trusts
    only the bridge gateway (fixed subnet), not the other containers.
42. **Admin routes keep `ADMIN_TOKEN`, separate from API keys.** Re-indexing with the LLM extractor spends tokens and
    retention deletes data; a leaked caller key must not do either. Both use the `Authorization` header, so admin
    routes do not also pass through the API-key guard. The token needs 16+ characters; wrong admin tokens (5) and
    wrong API keys (20) per client address and minute are counted *before* the comparison, so a correct guess
    after the limit is refused too.
43. **The profile folder stays the source of truth.** Uploading or deleting a profile document is a file operation
    followed by an incremental re-index (single flight, one pending pass); nothing is indexed that is not on disk.
    After `DELETE /profile` the demo profile is indexed again (an empty folder means "demo", since Docker creates an
    empty bind-mount directory); the response says so.
44. **Rate limits fail open.** A Redis outage lets requests through (logged once a minute): the limiter protects
    against bursts, it must not take the API down. Fixed one-minute windows per caller, reads and writes counted
    separately. Compose runs Valkey (BSD-licensed, Redis protocol) without persistence.
45. **Body limits come before authentication.** FastAPI reads and parses a body before any dependency (the auth guard
    included) runs, so an ASGI middleware refuses a declared `Content-Length` over the limit and counts the bytes
    that actually arrive (chunked bodies, `Transfer-Encoding` winning over `Content-Length` in h11): 1 MB for JSON,
    `UPLOAD_MAX_BYTES` for uploads, which must also declare their length (411 otherwise).
46. **Deleting a run leaves one content-free `run.deleted` audit row** and deletes its offer upload only when no
    other run uses it (uploads are de-duplicated by hash).
47. **Re-index after a profile change uses the rules extractor and every pass has a cost ceiling.** A caller can add
    documents, but only the admin decides to spend tokens on the LLM extractor (`/admin/rebuild-index?extractor=llm`,
    for the next pass only); `MAX_COST_PER_REBUILD_USD` stops a pass that would cost more. Profile text documents
    are capped at 1 MB.
48. **Deleting a run is a conditional delete** (`status <> 'running'`, in SQL): another replica may be executing it.
    Resume and retry claim a run with a conditional update of the status they read; the retention sweep re-checks
    "finished and old" in the same statement that deletes.
49. **Audit rows name profile documents by a hash** (`doc_<sha256[:16]>` of the path): file names often carry the
    candidate's name, and audit rows outlive the documents and `DELETE /profile`.
50. **`app.graphql` allows untyped decorators in mypy** (`disallow_untyped_decorators = false`, `pyproject.toml`):
    Strawberry's `@strawberry.type` / `@strawberry.field` are untyped; every resolver and type is still fully
    annotated and the rest of `app/` stays strict.
51. **GraphQL over a WebSocket runs subscriptions only.** A WebSocket context outlives its operations, so queries
    there would bypass the per-request read charge and share DataLoader caches for the connection's lifetime;
    `Schema.stream` allows only subscriptions, `Schema.execute` (HTTP) everything else.
52. **A golden run on the `local` profile (a 2B model) is a smoke test, not a verdict.** Four runs on the same code
    (2026-12-08) gave identical extraction F1 (0.933) and status accuracy (0.944) but grounding 0.84–1.0 and coverage
    0.72–0.98: the writer and judge sample differently each time, and a case with two matched requirements swings
    coverage from 1.0 to 0.0 on one omitted keyword. A writer-side metric below threshold there is judged on a second
    run before anyone looks for a cause; the eval gate stays on the fake and `cheap` profiles.
53. **The web export's CSP allows inline scripts by hash, computed when a page is first served.** A Next.js static
    export ships each page with inline `self.__next_f.push(...)` scripts, so `script-src 'self'` alone breaks it and a
    nonce needs a server render. `app/api/web.py` hashes each page's inline scripts once (cached by path and mtime)
    and sends `script-src 'self' 'sha256-…'`; `style-src` keeps `'unsafe-inline'` for React style attributes, which
    cannot run code or send data. A build placed after start-up needs a restart (the mount is decided once).
54. **Local mode trusts a request only if `Host` and every `X-Forwarded-Host` name this machine.** The Next.js dev
    proxy sets `Host` to the API's own address (`changeOrigin`) and passes the browser's in `X-Forwarded-Host`;
    checking `Host` alone let another site's page reach a local API through `pnpm dev` (DNS rebinding). Production
    behind a real proxy uses `API_KEYS`, where this check does not apply.
55. **Third-party GitHub Actions are pinned to a commit SHA, GitHub's own (`actions/*`) to a major tag.** A tag can be
    moved by its owner; a SHA cannot. Dependabot (`.github/dependabot.yml`) proposes the bumps with the version in a
    comment; `tests/unit/test_workflows.py` fails on an unpinned third-party action or a job without explicit
    token permissions.
56. **The cost model prices measured tokens, not estimates, and states its source** (`scripts/cost_model.py`,
    `docs/cost-model.md`). It reuses `effective_tasks` and `compute_cost`, so a table cannot disagree with what a run
    or `POST /runs/estimate` would charge; the eval-only `judge` is left out; a `local`-profile golden result is used
    only when no other exists, with a note (a 2B model's token counts are not a cloud model's). Cache writes are left
    out of the caching scenario (one write per cache lifetime), and break-even counts a GPU as a fixed monthly cost:
    one GPU pays off from 730 × price / API cost per run, or never if a fully used GPU is still dearer per run.
57. **Load tests use k6 from its Docker image against the real API on fake models** (`loadtest/`,
    `scripts/e2e_server.py --load`). k6 gives ramping, per-request thresholds and summaries without a Python
    dependency tree (Locust needs gevent) and nothing is installed on the host. The fake models wait a fixed latency
    with `asyncio.sleep` and the fake provider gets the cloud providers' `max_concurrency` (8), so the test measures
    the API, database and MCP servers plus the same model-slot queueing production has; the rate limiter is raised
    out of the way and the key travels only through the environment (`docker run -e LOAD_API_KEY`).
58. **MCP tool results are validated with a validator compiled once per output schema** (`agentkit/mcp/validation.py`).
    The load test found the API process CPU-bound at ~11 runs/s once the model-slot cap was lifted, and a profile put
    most of a run's CPU into mcp 1.30's per-call `jsonschema.validate`: it checks the tool's output schema against
    the metaschema and compiles a new validator on every call (1-4 ms each, ~8 calls a run). mcp 2.x caches the
    compiled validator itself; moving to mcp 2 renames result fields and needs a new `langchain-mcp-adapters`, more
    than the load test's one-day budget, so the gateway installs a backport on each session instead: same checks and
    messages (a parity test runs both against every outcome), and a test that fails when the SDK hook changes, so
    the backport is removed with the upgrade. Results are still validated: skipping validation was not an option.
59. **The nightly golden set is a report; the PR smoke subset is the gate** (`.github/workflows/evals.yml`,
    `eval-gate.yml`). A night on real models costs a few dollars and varies with the provider, so a missed threshold
    shows on the step (`continue-on-error`) and in the uploaded report instead of failing the workflow; what blocks a
    merge is the three-case `cheap` run every PR makes against `golden-smoke.json`. A scheduled run has no inputs, so
    each input's default is restated in the workflow's `env:` (the `cheap` profile, a $3 cap); the golden job runs
    only when the `ANTHROPIC_API_KEY` secret exists and says so with a warning when it does not; checkouts keep no
    credentials and results are artifacts, never commits.
60. **Governance documents cite the code in a checked form** (`tests/unit/doc_refs.py`, specs/013 design.md
    "References"). A claim such as "uploads are deleted after a day" goes stale silently, so each one names its
    proof as inline code, `` `kind: value` ``, and a unit test resolves every reference: a test must exist at module
    level, run in CI (not `live`, not skipped unconditionally, not commented out) and not be a document test; a code
    name must be defined in the file, not imported; a table must be created by a migration, `app/db.py` or the
    installed checkpointer; an audited action must be written by an `AuditEntry` call; a result must be a committed
    eval JSON. Inline code that only looks like a reference fails too, so a typo cannot exempt a claim. The check is
    AST- and text-based on purpose: importing test modules would run their fixtures' imports.
61. **`pii_scope()` is the one way to pseudonymise a model call, and a nested scope joins the open one**
    (`app/guardrails/pii.py`). Graph nodes open it through `traced`; the knowledge-graph build and the evaluation
    judge open it around each call, so a placeholder never outlives the call that restores it. A helper that opens a
    scope inside a node's scope adds its foreign sources to the node's pseudonymiser instead of replacing it:
    replacing it would forget which contacts are the offer's and report redactions outside the node's events.
62. **Unexpected errors are masked where they would reach a model, and cut where they are kept**
    (`mcp_servers/common.py::logged`, `agentkit/tracing`). FastMCP wraps any tool exception as "Error executing tool
    X: …", which would hand the model a SQL error, a path or a row fragment; `logged` re-raises a `ToolError` (written
    for the model) unchanged and replaces anything else with "`<server>.<tool>` failed". Logs and traces keep an
    exception's type and the first 300 characters of its message (traces without the stack): enough to debug, too
    little to carry a profile or an offer.

63. **The API opens a new connection for every MCP request** (`app/mcp_client.py::per_request_http_client`,
    specs/014 AC4). A Kubernetes Service balances connections, not requests: a gateway that reused its connections
    would keep every call on the replicas it reached first, and a replica the autoscaler adds would get no traffic.
    The servers are stateless (no MCP session to keep), and inside the cluster a new connection costs far less than
    the tool call it carries. Holding a pool and recycling it on a timer was the alternative; it balances worse and
    adds a knob.
64. **`/readyz` checks the database only, once for a burst of probes** (`app/api/readiness.py`). A down MCP server
    degrades some runs and shows in `/health`, but taking the only API replica out of the Service for it would stop
    every request, including the ones that need no MCP server. The probe needs no key, so concurrent calls share one
    query and its answer is reused for `READYZ_CACHE_S` (1 s): the kubelet, the load balancer and the image
    healthcheck cannot turn polling into database load.
65. **The index hook asks the API to re-index instead of indexing itself** (`scripts/k8s_index.py`). The API's
    profile service already runs the re-index in the background, queues a second pass and keeps progress, so the job
    only needs `ADMIN_TOKEN` and the API's Service: no database URL, no embedding model, no provider key, and DNS plus
    the API are all its egress policy allows. The price is that a restart of the API loses the pass. The client
    notices (`idle`) and starts it again, up to three times.
66. **Helm keeps its release records in ConfigMaps on staging** (`HELM_DRIVER=configmap` in `deploy.yml`). Helm's
    default stores them as Secrets, which would make the deployer's Role grant Secrets in the namespace, including
    the app's. The records hold the rendered values, and those carry no secret (the chart only references them).
    Every manual `helm` command against staging must set the same driver; docs/deploy.md says so twice.
67. **Scanners run pinned and outside the tools' setup actions.** trivy runs from its image by digest in both
    workflows: a tag such as `latest`, or an action's version tag, can change under the workflow. checkov runs
    through `uvx` at a fixed version. `terraform test` uses `command = apply` against mock providers, so computed
    values (service account emails, addresses, the rendered RBAC) can be asserted without a project or credentials.
68. **kind images are tagged by their content** (`Makefile`, `k8s-up`). `dev-<12 characters of the image id>`
    changes only when the image does, so `helm upgrade` rolls the pods exactly when there is something new, and a
    second `make k8s-up` with nothing changed is quick. A fixed tag with `pullPolicy: Never` would leave old pods
    running a stale image.
69. **A backend that is down answers 503 with `Retry-After: 60`** (`app/services/errors.py`,
    `ServiceUnavailableError`). Blob Storage failing during an upload is not the caller's fault and passes on its own,
    so the API tells clients when to try again instead of a bare 500. The message names the error type and HTTP
    status, never the service's text, which can carry container and blob names.
70. **A parser passes a file on with `TryNextParser`** (`retrieval/parsers.py`). pypdf on a scan without a text layer
    and Document Intelligence when it is unreachable raise it, and the next parser in `parsers.prefer` takes the
    file. When every parser fails, the first transient error is raised, so the user reads "try again in a few
    minutes" rather than the last parser's "no text". Only timeouts, network errors, 408, 429 and 5xx are transient;
    a 401, 403 or 404 is not (retrying will not fix it), but it is logged as a warning like a transient one,
    because an operator has to act on it.
71. **Azure AI Search gets 10 seconds, retries included, then Postgres answers** (`retrieval/azure/search.py`,
    `SEARCH_TIMEOUT_S`, `RETRIES = 2`). The SDK's default of ten retries would hold a matching run for minutes, and
    the Postgres retriever has the same chunks. Document Intelligence gets three retries. Blob Storage keeps its
    three but waits about 1, 3 and 5 s instead of the SDK's 15, 18 and 24 s (`retrieval/azure/blobs.py`), so an
    upload during an outage gets its 503 in seconds, not after a minute.
72. **A change of embedding dimensions recreates the search index** (`AzureSearchIndex.ensure_index`). A vector
    field's dimensions cannot change, and the index is a copy that the next sync refills, so dropping it costs
    nothing. Every sync re-uploads every chunk; diffing by content was not worth it for one profile. Only an index
    with exactly this app's fields is ever dropped: one with other fields fails the sync, because a mistyped or
    shared `AZURE_SEARCH_INDEX` must never delete someone else's index.
73. **`.env.example` leaves `RETRIEVAL_BACKEND` and `DOCUMENT_PARSERS` commented out.** They override
    `config/retrieval.yaml`; a copied `.env` that set them would silently win over a later edit of the file.
    `BLOB_STORE` has no file to override, so it is set to its default.
74. **The live Azure tests skip per adapter** (`tests/live/test_azure_live.py`). A developer with a Foundry
    resource but no search service can still check the model call. The search test syncs an index named for the
    run, never the one in `AZURE_SEARCH_INDEX`, and drops it in fixture teardown so a failed cleanup does not hide
    the test's own failure.
75. **The `azure` provider has no default endpoint** (`config/models.yaml`, `base_url_required`, `base_url_hosts`).
    The OpenAI client falls back to `api.openai.com` without a base URL, so a missing `AZURE_AI_ENDPOINT` would send
    the tenant's prompts outside it. The router refuses before building a client, and accepts only https URLs on the
    Foundry and Azure OpenAI hosts, so a typo cannot point the calls elsewhere either.
76. **`AZURE_TOKEN_CREDENTIALS` names one credential per pod** (`templates/_helpers.tpl`, `oc.azureEnv`). `prod`
    still includes the managed identity credential, which on AKS reaches the node's identity through IMDS from any
    pod. Pods with a workload identity get `WorkloadIdentityCredential`; the others get `EnvironmentCredential`,
    which finds nothing unless someone sets its variables.
77. **The search index is compared with a chunks version, not the cache version** (migration 009,
    `kb_state.chunks_version`). `kb_state.version` moves on every graph write too, because it keys the profile
    caches; comparing the index with it showed the index as behind after every graph build, which sent operators to
    rebuild an index that was in step. Only writes to `documents` and `chunks` move the new counter.
78. **The index sync waits for its lock with a deadline** (`AzureSearchIndex._lock`, `LOCK_WAIT_S`, `SYNC_TIMEOUT_S`).
    The pool is autocommit, so a transaction-scoped lock would be released after its own statement; the sync keeps a
    session lock, polls `pg_try_advisory_lock` instead of blocking in Postgres, runs under a timeout, and closes a
    connection that cannot release the lock, so a lock left on a pooled connection cannot stop every later sync.
79. **A parsed file's change check hashes the parser and its text, not the bytes** (`retrieval/chunking.py`). The
    stored document is the text; with a hash of the bytes, switching `DOCUMENT_PARSERS`, or a fallback while Document
    Intelligence was down, kept the other parser's text until the file itself changed. The first ingest after the
    change re-chunks PDF and DOCX files once.
80. **`mcp-offers` reuses a parsed upload for an hour** (`mcp_servers/offers/service.py`, `PARSED_TTL_S`,
    `PARSED_CACHE_SIZE`). Document Intelligence bills per page, and a second run on the same file (a retry, another
    profile) would pay again. The cache is per process and bounded, and every lookup drops all expired entries, so
    the hour holds as a retention limit. Neither failures nor results reached because a preferred parser was briefly
    down are kept: the next run tries again. Redis was not used: the saving is small and the text of an offer would
    then outlive the process.
81. **Review findings are counted from commit trailers, and only from the last paragraph** (`agentkit/sdlc/git.py`,
    specs/016). `Review-Accepted: N` and `Review-Rejected: N` sit in the block with `Co-Authored-By`, as git's own
    trailer rule has it: a line of the same shape in the body is prose, not a count. A review-fix commit is one
    whose subject is a `fix:` naming `spec NNN` and the word `review`; one without trailers is reported as "not
    recorded", never as zero findings, so the report cannot claim a clean review that nobody wrote down. Most
    review fixes before the convention (it began with spec 015's second review) stay "not recorded": history is not
    rewritten to add them.
82. **A spec is done at the first commit of the last run of fully ticked `tasks.md` versions** (`agentkit/sdlc/specs.py`,
    `_done_at`). The commit that sets the status to `implemented` often comes days later, with the wrap-up of a
    stage; ending lead time there would measure the paperwork. A spec whose tasks are unticked again (a task added
    after review) starts a new run, so the done commit moves with it. Specs are read from `HEAD`, not the working
    tree, so the report does not change with uncommitted edits.
83. **LLM cost is grouped by the run's model profile, and a run without one is not estimated** (`scripts/sdlc_metrics.py`,
    `PROFILES_SQL`). A run started before profiles were recorded has `model_profile` NULL: it is shown as "server
    default (not recorded)" with its measured cost and no estimate, because the default may have changed since.
    Runs with per-task overrides get rows of their own and no estimate either: the profile's estimate prices the
    profile's models, not the override's. Only finished runs count (`scripts/cost_model.py`, `FINISHED_STATUSES`).
84. **Made-up secrets in tests are allowed by fingerprint, not by path** (`.gitleaksignore`, the `security` job in
    `.github/workflows/ci.yml`). The secret scan reads the whole history, and four test values (API keys of test
    users, an MCP token, an Azure connection string) look like keys to its generic rule. History is not rewritten
    to remove them, and a path allowlist for `tests/` would also hide a real key pasted into a test. A fingerprint
    names one commit, file, rule and line, so it waives exactly one finding: anything new still fails the scan.
    Each value is checked by hand before its line is added.
85. **The image scan waives a finding only for the paths it was seen in** (`deploy/trivyignore-image.yaml`, read by
    the image scans in `.github/workflows/ci.yml` and `.github/workflows/deploy.yml`). The scan also looks for
    secrets, and the Anthropic SDK's docstrings show a sample service-account object that its generic rule takes
    for a key. Turning secret scanning off for the image, or skipping `.venv`, would also hide a key baked into the
    image, or stop the vulnerability scan of the installed packages. The CI tree scan applies the accepted findings
    of `deploy/.trivyignore`, the same list the deploy config scan uses, so a waiver is written once with its reason.
