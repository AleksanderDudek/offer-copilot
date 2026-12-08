"""``GET /metrics/summary``: cost, latency, fallbacks, reviewer failures and guardrail hits for a time window,
checked against the SLO targets (``config/slo.yaml``) and alert rules (``config/alerts.yaml``), plus the latest
evaluation results (``evals/results/``). Everything comes from ``runs`` and the ``run_events`` log."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from psycopg_pool import AsyncConnectionPool

from app.config import ROOT
from app.slo import AlertsConfig, SloConfig, get_alerts_config, get_slo_config

DECISION_EVENTS = ("awaiting_triage", "awaiting_approval", "done", "error")


def _r(x: Any, digits: int = 4) -> float | None:
    return None if x is None else round(float(x), digits)


class MetricsService:
    def __init__(
        self,
        pool: AsyncConnectionPool[Any],
        results_dir: Path = ROOT / "evals" / "results",
        slo: SloConfig | None = None,
        alerts: AlertsConfig | None = None,
    ) -> None:
        self.pool = pool
        self.results_dir = results_dir
        self.slo = slo or get_slo_config()
        self.alerts = alerts or get_alerts_config()

    async def _fetch(self, sql: str, days: int) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, {"days": days, "decision": list(DECISION_EVENTS)})
            return list(await cur.fetchall())

    async def summary(self, days: int = 7) -> dict[str, Any]:
        window = "now() - make_interval(days => %(days)s)"
        runs_by_status, run_stats, llm, nodes, extra = await asyncio.gather(
            self._fetch(
                f"SELECT status, count(*) AS n FROM runs WHERE created_at > {window} GROUP BY status", days
            ),
            self._fetch(
                f"""WITH r AS (SELECT id, created_at, cost_usd FROM runs WHERE created_at > {window}),
                     firsts AS (
                       SELECT r.id,
                              extract(epoch FROM min(e.ts) - r.created_at) AS first_s,
                              extract(epoch FROM min(e.ts) FILTER (WHERE e.type = ANY(%(decision)s)) - r.created_at)
                                AS decision_s
                       FROM r JOIN run_events e ON e.run_id = r.id GROUP BY r.id, r.created_at)
                   SELECT
                     (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY cost_usd) FROM r) AS cost_p50,
                     (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY cost_usd) FROM r) AS cost_p95,
                     (SELECT coalesce(sum(cost_usd), 0) FROM r) AS cost_total,
                     (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY first_s) FROM firsts) AS first_p95,
                     (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY decision_s) FROM firsts) AS decision_p50,
                     (SELECT percentile_cont(0.95) WITHIN GROUP (ORDER BY decision_s) FROM firsts) AS decision_p95
                """,
                days,
            ),
            self._fetch(
                f"""SELECT data->>'task' AS task, (data->>'provider') || ':' || (data->>'model') AS model,
                           count(*) AS calls,
                           sum((data->>'cost_usd')::float) AS cost_usd,
                           percentile_cont(0.5) WITHIN GROUP (ORDER BY (data->>'latency_ms')::float) AS p50_ms,
                           percentile_cont(0.95) WITHIN GROUP (ORDER BY (data->>'latency_ms')::float) AS p95_ms,
                           count(*) FILTER (WHERE (data->>'fallback_index')::int > 0) AS fallbacks,
                           count(*) FILTER (WHERE (data->>'ok')::boolean IS FALSE) AS discarded
                    FROM run_events WHERE type = 'llm_called' AND ts > {window}
                    GROUP BY 1, 2 ORDER BY 1, 2""",
                days,
            ),
            self._fetch(
                f"""SELECT data->>'node' AS node, count(*) AS n,
                           percentile_cont(0.95) WITHIN GROUP (ORDER BY (data->>'ms')::float) AS p95_ms
                    FROM run_events WHERE type = 'node_finished' AND ts > {window}
                    GROUP BY 1 ORDER BY 1""",
                days,
            ),
            self._fetch(
                f"""SELECT
                      count(*) FILTER (WHERE type = 'node_finished' AND data->>'node' = 'reviewer'
                                       AND data->'summary'->'review' IS NOT NULL) AS reviews,
                      count(*) FILTER (WHERE type = 'node_finished' AND data->>'node' = 'reviewer'
                                       AND (data->'summary'->'review'->>'passed')::boolean IS FALSE) AS review_fails,
                      count(*) FILTER (WHERE type = 'guardrail_triggered') AS guardrail_hits,
                      count(DISTINCT run_id) AS runs_with_events
                    FROM run_events WHERE ts > {window}""",
                days,
            ),
        )
        by_status = {r["status"]: int(r["n"]) for r in runs_by_status}
        total_runs = sum(by_status.values())
        stats = run_stats[0] if run_stats else {}
        calls = sum(int(r["calls"]) for r in llm)
        fallbacks = sum(int(r["fallbacks"]) for r in llm)
        ex = extra[0] if extra else {}
        reviews, runs_seen = int(ex.get("reviews") or 0), int(ex.get("runs_with_events") or 0)

        values: dict[str, float | None] = {
            "time_to_first_event_p95_s": _r(stats.get("first_p95"), 3),
            "time_to_decision_p50_s": _r(stats.get("decision_p50"), 1),
            "time_to_decision_p95_s": _r(stats.get("decision_p95"), 1),
            "cost_per_run_p50_usd": _r(stats.get("cost_p50")),
            "cost_per_run_p95_usd": _r(stats.get("cost_p95")),
            "run_error_rate": _r(by_status.get("error", 0) / total_runs) if total_runs else None,
            "llm_fallback_rate": _r(fallbacks / calls) if calls else None,
            "reviewer_fail_rate": _r(int(ex.get("review_fails") or 0) / reviews) if reviews else None,
            "guardrail_hits_per_run": _r(int(ex.get("guardrail_hits") or 0) / runs_seen)
            if runs_seen
            else None,
        }
        budgets = self.slo.node_latency_ms
        return {
            "window_days": days,
            "runs": {
                "total": total_runs,
                "by_status": by_status,
                "cost_total_usd": _r(stats.get("cost_total")),
            },
            "values": values,
            "slo": [
                {**t.model_dump(), "value": values.get(t.metric), "met": t.met(values.get(t.metric))}
                for t in self.slo.targets
            ],
            "alerts": [
                {**a.model_dump(), "value": values.get(a.metric)}
                for a in self.alerts.rules
                if a.fires(values.get(a.metric))
            ],
            "llm": [
                {
                    "task": r["task"],
                    "model": r["model"],
                    "calls": int(r["calls"]),
                    "cost_usd": _r(r["cost_usd"]),
                    "latency_p50_ms": _r(r["p50_ms"], 0),
                    "latency_p95_ms": _r(r["p95_ms"], 0),
                    "fallback_rate": _r(int(r["fallbacks"]) / int(r["calls"])),
                    "discarded": int(r["discarded"]),
                }
                for r in llm
            ],
            "nodes": [
                {
                    "node": r["node"],
                    "runs": int(r["n"]),
                    "latency_p95_ms": _r(r["p95_ms"], 0),
                    "budget_ms": budgets.get(r["node"]),
                    "over_budget": bool(budgets.get(r["node"]) and r["p95_ms"] > budgets[r["node"]]),
                }
                for r in nodes
            ],
            "evals": await asyncio.to_thread(self.latest_evals),
        }

    def latest_evals(self) -> list[dict[str, Any]]:
        """The newest result file of each evaluation kind (``<timestamp>-<kind>.json``), aggregate only."""
        if not self.results_dir.is_dir():
            return []
        newest: dict[str, Path] = {}
        for path in sorted(self.results_dir.glob("*.json")):  # names start with a sortable UTC timestamp
            kind = path.stem.split("-", 1)[-1]
            newest[kind] = path
        out = []
        for kind, path in sorted(newest.items()):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(
                {
                    "kind": kind,
                    "file": path.name,
                    "created_at": data.get("created_at"),
                    "aggregate": data.get("aggregate") if isinstance(data.get("aggregate"), dict) else None,
                }
            )
        return out
