# MCP standards

Every agent in Offer Copilot reaches data and the network only through MCP tools (ADR 0001). This page is the
contract for those tools: how they are named, shaped, secured, versioned and tested. The `add-mcp-tool` skill
follows it step by step.

## Servers

| Server | Owns | Side effects | Transport port |
|---|---|---|---|
| `offers` | nothing persistent (reads `uploads` + blobs) | none | 8101 |
| `profile_kb` | profile documents, chunks, knowledge graph | none (rebuilds go through the API) | 8102 |
| `tracker` | `applications` (with status history) | writes, each with an `audit_log` row | 8103 |
| `legacy_ats` | `legacy_ats_statuses`, `legacy_ats_imports` | imports, each with an `audit_log` row | 8104 |

A table has exactly one owning server. Another server or the API reads it only when this page says so
(`offers` reads `uploads`, which the API writes on `POST /uploads` — API stage 11, specs/007).

## Tool catalogue

| Tool | What it is for |
|---|---|
| `offers.fetch_offer(url)` | download an offer page from an allow-listed job board (2 MB, 15 s) |
| `offers.parse_document(html \| file_ref, url?)` | clean text from a fetched page (JSON-LD JobPosting first) or an uploaded PDF/DOCX/MD/TXT/HTML file |
| `offers.parse_offer(html, url?)` | **deprecated** alias of `parse_document(html=...)`, removed in v4 |
| `profile_kb.search(query, k≤20)` | hybrid search over profile chunks |
| `profile_kb.list_documents()`, `get_document(doc_id)` | the profile documents |
| `profile_kb.graph_search(skill, hops, k≤20)` | direct / transferable / no match for one skill, with evidence chunk ids |
| `profile_kb.explain_path(from, to)` | shortest graph path between two entities, with evidence |
| `profile_kb.global_search(question, k≤10)` | questions about the profile as a whole (community summaries) |
| `profile_kb.canonicalize(names)` | offer skill names → taxonomy names |
| `profile_kb.kb_stats()` | counts of documents, chunks, entities, relations, communities |
| `tracker.save_application(application, actor)` | save an approved application (de-duplicated) |
| `tracker.list_applications(status?, limit≤200)`, `get_application(id)` | read applications |
| `tracker.update_status(id, status, note, actor, principal?)` | move an application; history and audit kept |
| `legacy_ats.find_candidate_status(offer_ref)` | live status from the employer's ATS (SOAP), cached export when it is down |
| `legacy_ats.import_export_csv(path)` | import a nightly CSV export from SFTP; idempotent |

## Naming and shape

- Tool names are `snake_case` verb–noun (`find_candidate_status`, not `candidateStatus` or `status`).
- The docstring tells a model **when** to call the tool and what it gets back; the first sentence must stand
  alone (clients show it as the description).
- Parameters are typed, simple and few; optional ones have defaults. Mutually exclusive inputs are checked in
  the tool (`parse_document`: exactly one of `html` / `file_ref`).
- Results are Pydantic models (structured content + JSON text). No free-form strings for data a caller acts on.
- Logic lives in `service.py` without MCP types; `server.py` wires FastMCP, maps errors and owns resources.

## Errors

A failed call raises `ToolError` with a sentence an agent can act on: what went wrong and what to do next.

| Situation | Example message |
|---|---|
| bad input | `pass exactly one of html or file_ref` |
| not found | `The ATS has no application for offer 'IT/9999/1': …` |
| dependency down | `legacy ATS (SOAP) did not answer after 3 attempt(s): … Try again in about 30 s.` |
| data the tool cannot map | `{"line": 7, "reason": "unknown KOD_STATUSU 'XYZ' (known: …)"}` in the import report; the rest is imported |

Never put stack traces, SQL, credentials, file-system paths outside the tool's own root, or raw third-party
payloads in an error: a SOAP fault contributes its code, never its `faultstring`; a rejected CSV value is quoted
at most 40 characters long. `logged()` records the exception type and the first 300 characters for operators.

## Untrusted content

Offer text, uploaded files, recruiter notes from the ATS and any web page are **untrusted data**. Servers return
them as data fields and say so in the server instructions; the graph wraps them in `<untrusted_offer>` before a
model sees them (`agentkit.context.wrap_untrusted`) and screens offers for injection (`app/guardrails`). A tool
never follows instructions found in content it returns.

## Idempotency and side effects

- Read tools have no side effects and may be retried freely.
- Write tools are idempotent by a natural key: `save_application` by offer URL or title + company;
  `import_export_csv` by the file's SHA-256 (the same file twice changes nothing) and by row hash + date (an older
  row never overwrites a newer status).
- Every write records `audit_log` in the same transaction (no change without a trace, no trace without a change),
  with the `actor` who asked for it. `principal` (the API caller behind a user change: `key:<id>`, `local`) is
  *advisory*: the server records what its client says. Only holders of `MCP_AUTH_TOKEN` can call the server, and
  the API is the only one in a deployment; a server exposed to other clients must take identity from its own auth
  instead (resource-server mode, DECISIONS 38).
- Writer and reviewer nodes never get write tools; writes happen after `human_approval` (constitution).
- Read tools may cache their results inside the server (`agentkit.cache`, ADR 0014) only when the key covers
  everything the result depends on: the arguments, the data version (`kb_state.version` for profile-kb, the fetch
  policy for offers) and the configuration that shapes the result. Write tools and failures are never cached; a
  cache outage is a miss, not an error. The tool's log line says `cache: hit|miss`.

## Limits

Each tool bounds its own work so a confused model cannot exhaust the server: result counts are clamped (`k≤20`,
`limit≤200`), downloads and exports are size-capped (offers 2 MB, exports 5 MB / 10 000 rows), outbound calls
have timeouts (`LEGACY_ATS_TIMEOUT_S`, `OFFERS_TIMEOUT_S`), offer URLs must match `OFFERS_ALLOWED_DOMAINS`, export
paths are confined to the export directory (no `..`, no absolute paths, no symlinks out).

## Resilience (calls to systems we do not control)

`legacy_ats` shows the pattern (`mcp_servers/legacy_ats/resilience.py`):

- **retry** transient failures (connection errors, timeouts, 5xx, SOAP `Server` faults) with exponential backoff
  and jitter, 3 attempts; a 4xx without a SOAP body is a configuration problem and is not retried;
- **circuit breaker** per dependency: after 3 consecutive failed *attempts* (one tool call whose retries all
  fail is enough) it opens for 30 s and the tool fails fast with "try again in about N s"; then one trial call
  (half-open) closes or reopens it;
- answers are not failures: "not found" or a client fault never trips the breaker;
- configuration errors (SFTP host key not trusted, login refused) are reported as such, not retried;
- **degrade, don't fail**: `find_candidate_status` answers from the last imported export with `live=false`,
  `as_of` and a warning naming the date when SOAP is down.

## Anti-corruption layer

Legacy vocabularies never leak into the app. `legacy_ats/acl.py` maps ATS codes (`ZGL`, `ROZM`, `ODRZ` …) to the
tracker's `ApplicationStatus`, Polish dates (`DD.MM.YYYY`) to `date`, empty markers (`BRAK`, `-`, `NULL`,
`00.00.0000`) to `None`, and
rejects anything else with a readable reason. Exports are decoded as UTF-8 or Windows-1250, with `;` or `,`.
SOAP is parsed with `defusedxml` (no entities, no external DTDs).

## Transports and security

- **stdio** (default): the API spawns each server as a child process; nothing listens on the network.
- **streamable HTTP** (`--transport http`, compose, Kubernetes): every request needs
  `Authorization: Bearer $MCP_AUTH_TOKEN` (constant-time compare, `401` + `WWW-Authenticate` otherwise); the API
  sends the same token. Exactly one `Authorization` header is accepted; websocket connections are refused. A
  server bound beyond loopback **refuses to start** without a token (fail closed), so compose needs
  `MCP_AUTH_TOKEN` in `.env`.
- **Stateless**: the HTTP app runs with `stateless_http=True` (`mcp_servers/common.py`), so no session lives on
  the server and a Kubernetes Service may send any request to any replica. Tools therefore rely on no session
  state: no server-to-client notifications, sampling or elicitation, and the trace context travels in each
  request's `_meta`. The API's client (`app/mcp_client.py`) keeps no idle connection, so the Service, which
  balances connections rather than requests, spreads the calls across replicas.
- **Host check** (DNS-rebinding protection): loopback is always accepted; service names go in
  `MCP_ALLOWED_HOSTS` (`mcp-offers:*,…`; compose sets it). Unknown `Host` headers get `421`.
- Why a shared token and not OAuth 2.1: these servers are called service-to-service inside one deployment, by one
  client. The MCP SDK's resource-server mode (`AuthSettings` + `TokenVerifier`) is the upgrade path when a server
  is exposed to third-party clients (`docs/DECISIONS.md`).
- Secrets (`MCP_AUTH_TOKEN`, `LEGACY_ATS_SFTP_PASSWORD`) come from the environment only and never appear in
  results, errors or logs (`describe()` of an export source omits the password).

## Observability

`@logged(server)` wraps every tool: one JSON log line per call (tool, ms, ok/error) and an `mcp:<server>.<tool>`
span that joins the caller's trace through the W3C `traceparent` in the request `_meta`
(`docs/observability.md`).

## Versioning and deprecation

- Adding an optional parameter or a result field is compatible; renaming or removing either is not.
- An incompatible change ships as a new tool; the old one stays as a thin alias with **deprecated** in its
  docstring and a removal version, for at least one major version (`parse_offer` → `parse_document`, removed in
  v4).
- Server instructions and this catalogue are updated in the same change.

## Testing

- Unit: service functions without MCP (`tests/unit/test_legacy_ats.py`, `test_offers.py` …), the SOAP client
  against the in-process mock, retry and breaker with a fake clock.
- Contract: a real stdio session per server (`tests/integration/test_mcp_stdio.py`,
  `test_legacy_ats.py::test_mcp_tools_over_stdio`): tool listed, schema fields, happy path, error path.
- HTTP transport: a real FastMCP server under uvicorn — token, allowed host, refused host
  (`tests/unit/test_mcp_auth.py`); a session that crosses two server instances and a connection per request
  (`tests/unit/test_mcp_http_replicas.py`).
- Graph nodes call tools through `ToolGateway`; tests use `FakeTools` (`tests/graph_fakes.py`).

## Local legacy stack

```bash
docker compose --profile legacy up -d     # legacy-soap :8180 (WSDL at /ats?wsdl), legacy-sftp :2222, mcp-legacy-ats :8104
LEGACY_MOCK_FAIL_EVERY=3 docker compose --profile legacy up -d legacy-soap   # every 3rd call answers 503
```

Without compose, `python -m mcp_servers.legacy_ats.server` reads the export from `deploy/legacy/export/` and
calls SOAP at `LEGACY_ATS_SOAP_URL` (run the mock with
`uvicorn mcp_servers.legacy_ats.mock_soap:app --port 8180`).
