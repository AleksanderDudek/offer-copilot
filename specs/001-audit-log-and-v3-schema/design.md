# 001 — Audit log and v3 schema: design

## Context
Postgres holds runs, events, checkpoints and the tracker (`db/migrations/003_app.sql`). The tracker is written only
through the `tracker` MCP server (`mcp_servers/tracker/service.py`); human decisions arrive at
`POST /runs/{id}/resume` (`app/api/runs.py`).

## Approach
- **Migration `004_v3.sql`**: `audit_log` (append-only by trigger), `prune_audit_log(keep_days)`, `uploads`,
  `chunks.chunk_strategy`, `runs.mode | file_ref | trace_id`, the wider `runs.status` check.
- **`app/audit.py`**: `record(conn, AuditEntry)` inserts one row (trace id taken from `agentkit.tracing`
  when not given); `query(pool, ...)` reads. `AuditEntry` validates `details`: flat JSON, scalars or short
  lists, ≤ 2 KB serialised — content (CV, offer, message) cannot slip in by accident.
- **Tracker**: `save` / `update_status` take `actor` and write the audit row inside the same transaction as the
  change. MCP tools gain `actor: Literal["user", "agent"] = "agent"`; the API passes `user`.
- **RunManager**: `run.created`, `run.decision`, `run.retried` rows (actor `user`).
- **`app/retention.py`**: `delete_run(pool, checkpointer, run_id)` (checkpointer `adelete_thread` + row delete +
  audit), `sweep_runs(pool, checkpointer, older_than_days)` (finished runs only).
- **`GET /audit`** in `app/api/routes.py`.

```mermaid
flowchart LR
  UI -- PATCH /applications --> API -- update_status(actor=user) --> MCP[tracker MCP] --> TX[(applications + audit_log, one tx)]
  UI -- POST /runs/id/resume --> API -- run.decision --> AUD[(audit_log)]
  Graph[human_approval] -- save_application(actor=agent) --> MCP
```

## Interfaces
- `app.audit.AuditEntry(actor, action, entity, entity_id=None, run_id=None, details={}, trace_id=None)`
- `await app.audit.record(conn, entry) -> int` (row id); `await app.audit.query(pool, entity=, entity_id=, run_id=, limit=) -> list[dict]`
- `await app.retention.delete_run(pool, checkpointer, run_id) -> bool`; `await app.retention.sweep_runs(pool, checkpointer, older_than_days) -> list[str]`
- MCP `tracker.save_application(application, actor="agent")`, `tracker.update_status(application_id, status, note="", actor="agent")`
- HTTP `GET /audit?entity=&entity_id=&run_id=&limit=50` → `[{id, ts, actor, action, entity, entity_id, run_id, trace_id, details}]`

Actions: `application.created`, `application.updated`, `application.status_changed`, `run.created`,
`run.decision`, `run.retried`, `run.deleted`.

## Data
```sql
audit_log(id bigserial, ts, actor, action, entity, entity_id, run_id, trace_id, details jsonb)
uploads(id, filename, content_type, size_bytes, sha256, purpose offer|profile, blob_uri, created_at)
chunks.chunk_strategy text NOT NULL DEFAULT 'markdown_headers'
runs.mode full|quick, runs.file_ref → uploads(id), runs.trace_id; status += awaiting_triage, stopped
```
`audit_log.run_id` has no foreign key on purpose: the row outlives the run.

## Alternatives considered
| Option | Why not |
|---|---|
| Audit in the API only | agent-side tracker writes (after approval) would be missed |
| Audit via Postgres triggers on `applications` | no actor / run context in the trigger; harder to test intent |
| Store full before/after snapshots | duplicates CV content into a table that must survive deletion |

## Risks and mitigations
- Agent passes `actor="user"` → the tool is only reachable by `human_approval` (writer/reviewer have no write
  tools); real identity comes with auth in stage 11.
- Audit table growth → `prune_audit_log(keep_days)`; retention policy in `docs/governance/data-retention.md` (stage 14).

## ADRs
- none (follows ADR 0003: Postgres for everything)
