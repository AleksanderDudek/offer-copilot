# 006 — Offer documents over MCP, legacy ATS adapter, MCP standards: design

## Approach
- **mcp-offers**: `parse_upload(data, filename, prefer)` picks HTML parsing for saved pages and the retrieval
  document parsers (PDF, DOCX, MD, TXT) otherwise; `parse_document(html | file_ref, url)` resolves `file_ref`
  through `uploads` (purpose `offer`) and `LocalBlobStore(UPLOADS_DIR)`; PDF parsing runs in a thread. The DB pool
  opens lazily (fetching and HTML parsing never need it). `parse_offer` stays as a deprecated alias.
- **Graph**: `OfferState.file_ref`, `input_kind: "file"`; the supervisor routes `file_ref` first; the analyst
  calls `parse_document {"file_ref"}` (or `{"html","url"}` after `fetch_offer`).
- **mcp-legacy-ats** (`mcp_servers/legacy_ats/`):
  - `acl.py` — legacy code table → `ApplicationStatus`, dates, placeholders, offer-number validation, `row_hash`.
  - `soap.py` — SOAP 1.1 envelope built with escaping; responses parsed with `defusedxml`; faults: `BRAK_APLIKACJI`
    → not found, `Client*` → request error, the rest transient. `ats.wsdl` is the contract.
  - `resilience.py` — `call_with_retry` (3 attempts, backoff + jitter) and `CircuitBreaker` (closed → open after
    3 failed attempts → half-open after 30 s; only the trial call frees the trial slot, a cancelled call
    counts neither way).
  - `exports.py` — `LocalExportSource` and `SftpExportSource` (asyncssh) behind one `read(path)`, path
    confinement, 5 MB cap, `known_hosts="none"` only for the local mock.
  - `service.py` — CSV decode (UTF-8-sig, then cp1250), delimiter sniffing, newest-row-wins mapping, import keyed
    by file SHA-256 with a guarded upsert (`row_hash` differs and not older), audit in the same transaction;
    `find_status` with fallback to `cached_status` (`as_of` = when the status was recorded).
  - `mock_soap.py` — Starlette app serving the WSDL and both operations from the export files;
    `LEGACY_MOCK_FAIL_EVERY` injects 503s.
  - Migration `005_legacy_ats.sql`: `legacy_ats_imports`, `legacy_ats_statuses`.
- **MCP over HTTP**: `BearerAuth` pure-ASGI middleware around `streamable_http_app()`, run by uvicorn;
  `transport_security(MCP_ALLOWED_HOSTS)` keeps DNS-rebinding protection on for non-loopback binds; the API adds
  the header to streamable-HTTP connections.
- **Compose** profile `legacy`: `legacy-soap` (the app image running the mock), `legacy-sftp` (`atmoz/sftp`, export
  mounted read-only), `mcp-legacy-ats` (port 8104 on loopback). `.mcp.json` registers the server for Claude Code.

## Alternatives considered
- `zeep` + `spyne` — rejected: heavy for two operations, and `spyne` is unmaintained (ADR 0016).
- OAuth 2.1 resource-server mode for MCP — rejected for now: one internal client (DECISIONS 38).
- Calling SOAP without a breaker — rejected: an outage would cost a timeout per call and hammer the ATS.

## Risks
- The fallback can be a day old; `as_of` is the first time the status was recorded, so its age can be overstated
  (never understated).
- `atmoz/sftp` is amd64-only; on arm64 it runs emulated (verified locally).
- A WSDL change needs a hand edit of envelope/parser.
