# 001 — Audit log and v3 schema: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §8.2 (mcp-tracker), §12 (governance), §16 stage 2  ·  **Owner:** maintainer
(accepted autonomously: the maintainer asked for the whole v3 update to be planned and finished without review stops)

## Problem
Tracker changes and human decisions leave no trace outside the mutable `applications.status_history` and the
run's checkpoint, so nobody can answer "who approved this CV, when, and what did they change?" after the fact,
and deleting a run would erase that answer. v3 features (uploads, quick check, chunking strategies, tracing)
also need columns that do not exist yet.

## User stories
- As the user, I want every approval, rejection, revision request and tracker change recorded, so that I can see
  what happened to an application and when.
- As an operator, I want the audit trail to survive deleting a run or the profile, without keeping their content,
  so that retention and accountability do not conflict.
- As a developer, I want the v3 tables and columns in place, so that later stages only add behaviour.

## Acceptance criteria
- **AC1** — Given a fresh database, when migrations run, then `audit_log` and `uploads` exist, `chunks` has
  `chunk_strategy`, `runs` has `mode`, `file_ref`, `trace_id`, and `runs.status` accepts `awaiting_triage` and `stopped`.
- **AC2** — Given an `audit_log` row, when anything tries to `UPDATE` it or `DELETE` it directly, then the database
  refuses; only `prune_audit_log(keep_days)` deletes, and only rows older than `keep_days`.
- **AC3** — Given the tracker, when an application is saved (created or updated) or its status changes, then one
  audit row is written in the same transaction with actor, action, application id, run id and the status change —
  and no CV or message text.
- **AC4** — Given a run awaiting approval, when the user resumes it (approve / reject / revise / edits), then an
  audit row `run.decision` records the action, which fields were edited and the feedback length, with actor `user`.
- **AC5** — Given a run, when it is created or retried, then `run.created` / `run.retried` audit rows exist.
- **AC6** — Given a run id, when `delete_run` is called, then the run, its events and its checkpoints are gone,
  and a `run.deleted` audit row remains. `sweep_runs(days)` deletes finished runs older than `days`.
- **AC7** — Given audit rows, when `GET /audit?entity=&entity_id=&run_id=&limit=` is called, then rows come back
  newest first, filtered.

## Out of scope
- `DELETE /runs/{id}`, `DELETE /profile` endpoints and the periodic retention job (stage 11, `specs/0xx-api-ux`).
- Actor identity from authentication (stage 11 adds API keys; until then the API acts as `user`).
- Writing uploads (stage 5/11) — only the table.

## Constitution check
- [x] LLM calls only through `agentkit.llm` — none added
- [x] Data and network access only through MCP tools — the tracker audit lives inside the tracker MCP server
- [x] Provenance — n/a (no facts produced)
- [x] Untrusted input isolated — audit details hold ids and statuses, never offer/CV text
- [x] Testable without API keys
