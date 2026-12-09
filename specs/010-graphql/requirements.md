# 010 — GraphQL: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §9.2, ADR 0010  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
Integrations (an ATS, a reporting tool, a chat bot) want nested run data — offer, match, requirements with their
evidence and graph paths, usage — in one request, and to follow a run as it happens. REST answers with fixed
shapes (a run is one large document; a list needs one more request per run) and SSE suits browsers better than
services. Nothing may duplicate business logic or bypass the API's access rules.

## User stories
- As an integrator, I want one query for a run with exactly the nested fields I need.
- As an integrator, I want to start, resume and update through the same endpoint, and subscribe to a run's events.
- As the operator, I want GraphQL to obey the same authentication, rate limits and audit as REST, and to be safe
  against abusive queries.

## Acceptance criteria
- **AC1** — Given a finished run, when `query { run(id) { status offer { title } match { overallScore requirements {
  requirement status evidence { chunkId text } path { rendered } } } usage { total { costUsd } } } }` is sent to
  `/graphql`, then every value equals the corresponding value of `GET /runs/{id}` (contract test over the same run);
  an unknown id → `run: null` with no error.
- **AC2** — Given `runs(limit)` with nested `match`/`offer` fields, then run details are loaded through a DataLoader
  (one batched load for all runs of the query, not one per run); `applications(status)` lists tracker entries and
  can resolve each entry's `run`.
- **AC3** — Given `mutation { startRun(input: {...}) { runId } }`, `resumeRun(id, action, edits, feedback)` and
  `updateApplicationStatus(id, status, note)`, then they behave exactly as `POST /runs`, `POST /runs/{id}/resume`
  and `PATCH /applications/{id}` (same validation messages, same audit rows with the caller's principal); a
  service error becomes a GraphQL error with `extensions.code` (`NOT_FOUND`, `CONFLICT`, `INVALID_INPUT`,
  `CONFIG_ERROR`) and no stack trace; unexpected errors are masked.
- **AC4** — Given `subscription { runEvents(id, after) { seq type ts data } }` over `graphql-transport-ws`, then the
  client receives the same events as SSE (stored ones with `seq`, live `draftDelta` text with `seq: null`) and the
  stream completes when the run comes to rest.
- **AC5** — Given API keys are configured, then every GraphQL request (HTTP or WebSocket) without a valid key is
  refused (401 over HTTP; the WebSocket connection is rejected), a key may also arrive in the WebSocket
  `connection_init` payload (`{"Authorization": "Bearer …"}`); queries count against the read limit and each
  mutation also against the write limit. In local mode, a WebSocket or POST from another site (`Origin`,
  `Sec-Fetch-Site`) is refused.
- **AC6** — Given a query deeper than 10 levels, with more than 15 aliases or more than 2 000 tokens, then it is
  rejected before any resolver runs; mutations over `GET` are refused; introspection can be turned off
  (`GRAPHQL_INTROSPECTION=false`); GraphiQL is served only in local mode.

## Out of scope
- Persisted queries: the bundled UI and the planned Next.js UI use REST + SSE (ADR 0010); integrations send ad-hoc
  queries bounded by AC6.
- File uploads over GraphQL (use `POST /uploads`, then pass `fileRef`).
