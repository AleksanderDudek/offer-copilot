# 007 — API access, uploads and data lifecycle: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §9.1, §9.4, §12 (retention), §16 stage 11  ·  **Owner:**
maintainer (accepted autonomously, see specs/001)

## Problem
The API trusts every caller: anyone who can reach port 8000 can start paid runs or read the tracker. An offer
that exists only as a PDF cannot be analysed through the API, profile documents can only be changed on disk
followed by a script, and nothing ever deletes old runs or the candidate's data — although the candidate owns
it and the spec promises deletion and retention. All logic sits in two large route/manager modules, which the
coming GraphQL API would have to duplicate.

## User stories
- As a candidate running the app locally, I want it to work without any key, but not to be callable from other
  machines or from a malicious web page.
- As an operator exposing the API, I want callers to need a key, to be rate limited, and to see who did what.
- As a candidate, I want to upload an offer file (PDF, DOCX, MD, TXT, saved HTML) and analyse it like a link.
- As a candidate, I want to add, replace and remove my profile documents in the app and see the re-index
  progress; and to delete my whole profile or any run with everything derived from it.
- As an operator, I want finished runs and old audit rows removed after a configurable time.

## Acceptance criteria
- **AC1** — Given `API_KEYS` is set, when a request to a protected route has no key or a wrong one (in
  `Authorization: Bearer` or `X-API-Key`), then 401; with a valid key it is served and audit rows written for it
  name the key id (`details.principal`). `/healthz`, the UI shell and the OpenAPI docs stay public.
- **AC2** — Given no `API_KEYS` (local mode), when a request comes from outside `LOCAL_NETWORKS` or with a `Host`
  that is not in `LOCAL_HOSTS` (DNS rebinding), then 403 with a sentence that says how to enable keys; local
  requests are served.
- **AC3** — Given a principal over `RATE_LIMIT_WRITES_PER_MINUTE` (POST/PATCH/DELETE) or
  `RATE_LIMIT_READS_PER_MINUTE`, when it sends another request in the same minute, then 429 with `Retry-After`;
  limits are counted in Redis when `REDIS_URL` is set, in memory otherwise; a Redis outage does not take the API
  down.
- **AC4** — Given a file, when `POST /uploads` receives it, then a PDF/DOCX/MD/TXT/HTML file up to
  `UPLOAD_MAX_BYTES` whose content matches its type is stored (blob + `uploads` row, `upload.created` audit) and
  `{file_ref, filename, size_bytes, sha256}` returned; the same bytes again return the same `file_ref`; too large
  → 413, other types or mismatching content → 415, empty → 422.
- **AC5** — Given `POST /runs` with `file_ref` instead of `input`, when the upload exists, then the run starts
  with `input_kind: file` and the run list shows the file name; both or neither → 422, unknown ref → 422.
- **AC6** — Given a run that is not executing, when `DELETE /runs/{id}` is called, then the run, its events, its
  checkpoints and its uploaded offer file (unless another run uses it) are deleted, one `run.deleted` audit row
  remains, and the response is 204; an executing run → 409, unknown → 404.
- **AC7** — Given `RETENTION_DAYS` / `AUDIT_RETENTION_DAYS` > 0, when the periodic sweep (or `POST
  /admin/retention`) runs, then finished runs and audit rows older than that are deleted, together with offer
  uploads no run uses that are older than a day; runs awaiting a decision are kept.
- **AC8** — Given the profile, when `GET /profile/documents` is called, then each document with type, chunk
  count and update time is listed, plus whether the demo profile is in use; `POST /profile/documents` (MD, TXT,
  PDF, DOCX) saves the file into the profile folder (an existing name → 409 unless `replace=true`) and starts a
  re-index; `DELETE /profile/documents/{id}` removes the file and re-indexes; the demo profile is read-only (409).
- **AC9** — Given `DELETE /profile`, then every profile file, chunk, embedding, knowledge-graph row and
  extraction cache entry is deleted, a `profile.deleted` audit row with counts is written, and the demo profile is
  indexed again until a new document is added (the response says so; DECISIONS 43).
- **AC10** — Given a re-index (profile change, `POST /admin/rebuild-index`, legacy `/admin/rebuild-graph`), when
  it runs, then `GET /profile/rebuild` shows stage (`ingest` / `graph`), counts and errors; a request during a
  rebuild schedules one more pass instead of failing; only one rebuild runs at a time.
- **AC11** — REST routes are split by area and call `app/services/` (runs, uploads, applications, profile); the
  same services back the GraphQL API later.

## Out of scope
- OIDC (the `Authenticator` interface is ready for it), per-key quotas in money.
- Quick check, estimates, live draft, metrics, caching, parallel matching (spec 008); GraphQL (spec 009).

## Constitution check
- [x] LLM calls only through `agentkit.llm` — no new LLM calls (graph re-build uses the existing extractor task)
- [x] Data and network access only through MCP tools — graph nodes unchanged; the API (not an agent) stores uploads
  and profile files, mcp-offers reads uploads by `file_ref`
- [x] Provenance — profile deletion removes chunks and every graph row that cites them together
- [x] Untrusted input isolated — uploaded offers take the same path as fetched ones (screened, wrapped)
- [x] Secrets and PII — API keys from env, compared in constant time, never logged; deletion and retention cover
  personal data
- [x] Testable without API keys — fake provider; Redis limiter tested against a fake client
- [x] Every change audited — uploads, deletions, profile changes, retention sweeps
