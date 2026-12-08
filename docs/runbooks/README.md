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

| Symptom | Runbook |
|---|---|
| A run takes long to reach a decision; `alert: decision_slow` | [slow-run.md](slow-run.md) |
| Model calls time out or fail; `alert: fallbacks_frequent` | [provider-errors.md](provider-errors.md) |
| Tool calls fail; `/health` shows an MCP server down | [mcp-errors.md](mcp-errors.md) |
| Runs pile up in `running`, new runs start late | [run-backlog.md](run-backlog.md) |

## Tools used in every runbook

```bash
export API=http://127.0.0.1:8000 KEY=...                         # a key from API_KEYS (none needed in local mode)
curl -s -H "X-API-Key: $KEY" "$API/health" | jq                 # database, MCP servers, model config, knowledge base
curl -s -H "X-API-Key: $KEY" "$API/metrics/summary?days=1" | jq  # SLOs, alerts, per-task and per-node latency
curl -s -H "X-API-Key: $KEY" "$API/runs/$RUN" | jq '.status, .error, .trace_url'
psql "$DATABASE_URL" -c "SELECT seq, ts, type, data->>'task' AS task, data->>'latency_ms' AS ms
                         FROM run_events WHERE run_id = '$RUN' ORDER BY seq"
```

A run's `trace_url` opens its trace (Langfuse or Jaeger, `docs/observability.md`): one span per node, model call and
tool call, with timings.
