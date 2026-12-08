# 006 — Offer documents over MCP, legacy ATS adapter, MCP standards: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §10, §16 stage 8  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
Candidates often have an offer as a PDF or a saved page, not a link; the graph could only fetch URLs or take
pasted text. Employers' old recruitment systems hold the real status of an application, but speak SOAP, cp1250
CSV and their own status codes, and go down. The MCP servers had no written contract, and over HTTP anyone on the
network could call their tools.

## User stories
- As a candidate, I want to upload the offer file I have (PDF, DOCX, MD, TXT, saved HTML) and get the same
  analysis as for a link.
- As a candidate, I want an agent to tell me what the employer's system says about my application, even when that
  system is down (with how old the answer is).
- As an operator, I want the nightly export imported safely however many times the job runs, with rejected rows
  explained.
- As the maintainer, I want one page that says how every MCP tool is named, shaped, secured, versioned and tested.

## Acceptance criteria
- **AC1** — Given `parse_document` with exactly one of `html` or `file_ref`, when called, then HTML is parsed as
  before (JSON-LD first) and a `file_ref` is resolved through the `uploads` table and the blob store and parsed
  by the document parsers (`format`, `filename` in the result); both or neither, an unknown ref, a non-offer
  upload or a deleted blob give a `ToolError` sentence. `parse_offer` keeps working as a deprecated alias.
- **AC2** — Given a run started with `file_ref`, when the supervisor routes it, then `input_kind` is `file`, the
  analyst reads it only through `offers.parse_document`, and an unreadable file ends the run with a user-facing
  error.
- **AC3** — Given legacy records (codes, `DD.MM.YYYY` dates, `BRAK`/`-` placeholders, cp1250 or UTF-8, `;` or `,`),
  when mapped by the anti-corruption layer, then they become `LegacyApplicationStatus` with app statuses
  (`sent`/`interview`/`offer`/`rejected`) or a `LegacyDataError` with a readable reason.
- **AC4** — Given an export file, when `import_export_csv` runs, then valid rows are upserted, rejected rows are
  reported with line and reason, duplicates resolved newest-wins; the same file again changes nothing; an older
  row never overwrites a newer status; every import writes `audit_log` in the same transaction. Paths outside
  the export directory (`..`, absolute, symlinks out) are refused; local `file://` and `sftp://` sources work the
  same.
- **AC5** — Given `find_candidate_status`, when SOAP answers, then `live=true`; when it fails transiently, it is
  retried with backoff; after repeated failures a circuit breaker fails fast with "try again in about N s"; when
  it is down and the offer was imported before, the answer is the cached status with `live=false`, `as_of` and a
  warning. "Not found" and client faults never trip the breaker.
- **AC6** — Given the HTTP transport with `MCP_AUTH_TOKEN`, when a request lacks the exact bearer token, then 401;
  the API sends the token; with `MCP_ALLOWED_HOSTS`, an unknown `Host` gets 421 while loopback and the listed
  service names pass.
- **AC7** — Given `docker compose --profile legacy up`, then the SOAP mock (WSDL + 2 operations), an SFTP server
  with the export and `mcp-legacy-ats` run; `docs/mcp-standards.md` documents naming, schemas, errors, untrusted
  content, idempotency, limits, resilience, transports and auth, versioning and tests.

## Out of scope
- `POST /uploads` itself and upload size limits (stage 11; tests insert `uploads` rows directly).
- Calling `legacy_ats` from the run graph or syncing employer statuses into the tracker.
- OAuth 2.1 for MCP (documented upgrade path).

## Constitution check
- [x] LLM calls only through `agentkit.llm` — no new LLM calls
- [x] Data and network access only through MCP tools — uploads are read by mcp-offers; SOAP/SFTP by mcp-legacy-ats
- [x] Provenance — unchanged (document text enters the same offer pipeline)
- [x] Untrusted input isolated — uploaded offers go through the same screening; recruiter notes flagged untrusted
- [x] Secrets and PII — token and SFTP password from env only, never in results, errors or logs
- [x] Testable without API keys — mock SOAP in-process, local export source, fake clock for the breaker
- [x] Every tracker-like change audited — `legacy_ats.imported` audit entries
