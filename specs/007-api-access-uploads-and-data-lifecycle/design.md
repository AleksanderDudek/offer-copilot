# 007 — API access, uploads and data lifecycle: design

## Approach
- **Services** (`app/services/`): `runs.py` (the run manager moves here unchanged in behaviour, plus `delete`),
  `uploads.py` (validate, store, de-duplicate, audit), `applications.py` (tracker through MCP), `profile.py`
  (documents, deletion, single-flight re-index with progress), `retention.py` (sweep loop). Routes call services
  only; services raise domain errors (`NotFoundError`, `ConflictError`, `InvalidInputError`, …) that one exception
  handler maps to HTTP statuses.
- **Routes** (`app/api/routes/`): `runs.py`, `uploads.py`, `applications.py`, `profile.py`, `admin.py`,
  `system.py` (health, models, audit, UI shell). `app/api/deps.py` gives services from `app.state` and the guard.
- **Auth** (`app/api/auth.py`): `Authenticator` protocol → `Principal(id, kind)`. `ApiKeyAuthenticator` reads
  `API_KEYS` (`id:key,…`; a bare key gets id `default`), accepts `Authorization: Bearer` or `X-API-Key`, compares
  with `hmac.compare_digest` against every key. `LocalAuthenticator` (no keys): client address in
  `LOCAL_NETWORKS` and `Host` in `LOCAL_HOSTS`. The principal goes into a context variable that
  `app.audit.record` adds to `details.principal`.
- **Rate limit** (`app/api/ratelimit.py`): fixed one-minute windows per principal and bucket (`read` / `write`).
  `MemoryLimiter` (dict, expired windows dropped), `RedisLimiter` (`INCR` + `EXPIRE` in a pipeline, key
  `rl:<bucket>:<principal>:<window>`); a Redis error lets the request through and logs once per minute. One
  dependency (`guard`) authenticates, then limits; protected routers declare it.
- **Uploads**: `POST /uploads` (multipart). Read in 64 KB chunks up to `UPLOAD_MAX_BYTES` + 1 (413 beyond).
  Type from the extension, checked against content: `%PDF-` for PDF, a ZIP with `word/document.xml` for DOCX, valid
  UTF-8 without NUL for MD/TXT/HTML. Blob in `LocalBlobStore(UPLOADS_DIR)`, row in `uploads` (id `up_<hex>`),
  same `sha256` + purpose → existing row. Compose shares an `uploads` volume between the API and mcp-offers.
- **Runs**: `RunRequest.input` optional + `file_ref`; exactly one. A file run stores the file name as `input` (for
  lists) and `file_ref` in the row and the graph state. `DELETE /runs/{id}` → `retention.delete_run` (+ the upload
  if no other run references it) and the in-memory event buffer is dropped.
- **Retention**: `RETENTION_DAYS`, `AUDIT_RETENTION_DAYS` (0 = keep), `RETENTION_SWEEP_HOURS` (default 24). The
  lifespan starts a loop that sweeps runs, prunes the audit log and removes orphaned offer uploads (older than
  1 day, no run); `POST /admin/retention` runs one sweep now and returns the counts.
- **Profile**: the profile folder stays the source of truth (ingest is incremental and removes documents whose
  file is gone). `POST /profile/documents` writes `<PROFILE_DIR>/<safe name>` (`[A-Za-z0-9._ -]`, extension kept);
  `DELETE /profile/documents/{id}` deletes the file the row points to; `DELETE /profile` deletes the supported files
  in the folder and, in one transaction, documents (chunks cascade), graph tables, extraction and resolution
  caches. While the demo folder is in use, writes answer 409 except the first upload, which creates `PROFILE_DIR`
  (the demo stops being used — the response says so). Compose mounts `./data/profile` read-write for the API only.
- **Re-index job** (`ProfileService.rebuild`): one asyncio task; a request while it runs sets `pending` so one
  more pass follows; progress `{status, stage, started_at, finished_at, pending, ingest, graph, error}`. Admin
  `rebuild-index` (and the old `rebuild-graph`) use it.

## Alternatives considered
- Uploaded profile documents in the blob store instead of the folder — rejected: two sources of truth; ingest
  and the MCP server already read the folder.
- Token bucket / sliding window — rejected for now: a fixed window is enough for a single-user tool and is one
  Redis command; documented burst at window edges.
- Client-IP check alone for local mode — rejected: a browser on the same machine can be pointed at the API by
  DNS rebinding; the `Host` check closes it.

## Risks
- `LOCAL_NETWORKS` must include the Docker gateway in compose (the port is published on 127.0.0.1 only, so
  only the host can reach it); documented in `.env.example`.
- Deleting a profile file while a run reads evidence: the run keeps its copied evidence; new runs see the new
  index after the re-index finishes.

## Security review (before commit)
The `security-reviewer` found ten issues; all are fixed with tests (DECISIONS 41–49): cross-site requests in local
mode, unbudgeted LLM re-index open to callers, unbounded bodies before authentication, profile parsing on the event
loop, delete/resume races across replicas, file names in audit rows, unlimited failed admin/API-key attempts, local
mode behind a proxy, compose containers counting as local, and the tracker's advisory `principal` (documented in
`docs/mcp-standards.md`).
