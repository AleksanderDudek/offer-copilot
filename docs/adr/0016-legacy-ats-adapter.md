---
status: accepted
date: 2026-12-08
---

# 0016 — Legacy ATS behind an MCP adapter: anti-corruption layer, retry + breaker, degrade to the export

## Context and problem statement
Spec §10 asks for `mcp-legacy-ats`: an adapter to a simulated old recruitment system with a SOAP endpoint and a
nightly CSV export on SFTP. Old systems speak their own vocabulary (status codes, Polish dates, cp1250 files),
fail in bursts and are slow. Agents must get clean, typed answers and errors they can act on.

## Decision drivers
- legacy vocabulary must not leak into the app or prompts
- an ATS outage must not stall runs or hammer the ATS
- imports must be safe to repeat (cron, retries, the same file twice)
- no heavy SOAP framework for two operations

## Considered options
1. `zeep` (SOAP client from WSDL) + `spyne` mock, tool calls straight to SOAP
2. Hand-written SOAP 1.1 envelope + `defusedxml` parser, an explicit anti-corruption layer, retry + circuit
   breaker, and a local copy of the export as fallback

## Decision outcome
Chosen: **option 2**. Two operations do not justify a WSDL-driven client; building the envelope with escaping and
parsing with `defusedxml` keeps XML attacks out and the code readable. `acl.py` is the only place that knows the
legacy codes; it maps them to `ApplicationStatus` and rejects the rest with a reason. SOAP calls run through
`call_with_retry` (3 attempts, exponential backoff with jitter) and a per-dependency circuit breaker (opens for
30 s after 3 consecutive failed attempts); "not found" and client faults are answers, not failures. When SOAP is down,
`find_candidate_status` answers from the last imported export with `live=false`. Imports are idempotent by file
SHA-256 and by row hash + date, and write `audit_log` in the same transaction.

### Consequences
- Good: agents see four statuses and readable errors; a dead ATS costs one fast failure, not a timeout per call.
- Good: the mock SOAP server and SFTP container (compose profile `legacy`) make the whole path testable locally.
- Bad / trade-off: a WSDL change needs a hand edit of the envelope/parser (the contract file is versioned next to
  the code: `mcp_servers/legacy_ats/ats.wsdl`).
- Bad / trade-off: the fallback can be a day old; the answer says so (`live=false`, `as_of`, and a warning that names the date).

## Links
- docs/spec.md §10 · Feature spec: specs/006-mcp-documents-and-legacy-ats · Code: `mcp_servers/legacy_ats/`
- docs/mcp-standards.md (resilience, anti-corruption layer)
