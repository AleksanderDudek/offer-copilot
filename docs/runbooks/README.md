# Runbooks

For the person on call: from a symptom to its cause and a fix. Each runbook names its signals the same way, so a
test (`tests/unit/test_runbooks.py`) can check that every one of them still exists in the code or config:

| Written as | Means | Where it lives |
|---|---|---|
| `` `alert: <name>` `` | an alert on the dashboard and in `GET /metrics/summary` → `alerts` | `config/alerts.yaml` |
| `` `metric: <name>` `` | a value in `GET /metrics/summary` → `values` (also the dashboard) | `app/services/metrics.py` |
| `` `event: <type>` `` | a run event: the run page's activity log, `GET /runs/{id}/events`, table `run_events` | `app/`, `agentkit/` |
| `` `log: <message>` `` | a log line's `message` (JSON logs: filter on it) | `app/`, `agentkit/`, `mcp_servers/` |
| `` `config: <file>#<key>` `` | a key in a YAML file (dotted path) | `config/*.yaml` |
| `` `setting: <NAME>` `` | an environment variable read by `app/config.py` | `.env`, the deployment |
| `` `field: <path>` `` | a field of an API response (`/health`, `/metrics/summary`; dotted path) | `app/` |
| `` `task: <key>` `` | a per-task key in `config/models.yaml` (`tasks.<task>.<key>`, or `MODEL__<TASK>`) | `agentkit/llm/config.py` |

| Symptom | Runbook |
|---|---|
| A run takes long to reach a decision; `alert: decision_slow` | [slow-run.md](slow-run.md) |
| Model calls time out or fail; `alert: fallbacks_frequent` | [provider-errors.md](provider-errors.md) |
| Tool calls fail; `/health` shows an MCP server down | [mcp-errors.md](mcp-errors.md) |
| Runs pile up in `running`, new runs start late | [run-backlog.md](run-backlog.md) |

## Tools used in every runbook

```bash
API=http://127.0.0.1:8000
read -rs KEY                                       # paste a key from API_KEYS: not echoed, not in the shell history
api() { curl -s -H @- "$API$1" <<<"X-API-Key: $KEY"; }   # the key goes in on stdin, never on a command line
api /health | jq                                   # database, MCP servers, model config, knowledge base
api "/metrics/summary?days=1" | jq                 # SLOs, alerts, per-task and per-node latency
api "/runs/$RUN" | jq '.status, .error, .trace_url'
psql -v run="$RUN" <<'SQL'
SELECT seq, ts, type, data->>'task' AS task, data->>'latency_ms' AS ms
  FROM run_events WHERE run_id = :'run' ORDER BY seq;
SQL
```

`psql` here takes its connection from `PGSERVICE` (`~/.pg_service.conf`) or `PGHOST` and friends with the password in
`~/.pgpass`, so the database password never sits in a command line that `ps` shows; `-v` passes the run id as a
quoted value, not as text spliced into the SQL. In local mode the API needs no key: leave `KEY` empty.

A run's `trace_url` opens its trace (Langfuse or Jaeger, `docs/observability.md`): one span per node, model call and
tool call, with timings.
