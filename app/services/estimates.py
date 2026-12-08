"""``POST /runs/estimate``: expected cost and duration of a run for a model profile, before it starts.

Token counts per task come from recent finished runs of the same mode (median, with p10 / p90 as the range) once
there are enough of them, and from ``config/cost_model.yaml`` before that. Cost = tokens × the price of the model
each task resolves to for the requested profile and overrides; duration = calls × latency, task after task.
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from psycopg_pool import AsyncConnectionPool

from agentkit.llm.config import ConfigError, get_models_config
from agentkit.llm.usage import compute_cost
from app.services.model_choice import check_model_choice
from app.slo import CostModel, TaskPrior, get_cost_model

Mode = Literal["quick", "full"]
PRIOR_RANGE = (0.6, 2.0)  # low / high multipliers without history


@dataclass(frozen=True)
class TaskUsage:
    """Per-run totals of one task: calls and tokens (one value per past run, or the prior)."""

    calls: list[float]
    input_tokens: list[float]
    output_tokens: list[float]


NEVER_CALLED = TaskUsage([0.0], [0.0], [0.0])  # with history: a task no recent run called costs nothing


def _quantile(values: list[float], q: float) -> float:
    if len(values) == 1:
        return values[0]
    cuts = statistics.quantiles(values, n=10, method="inclusive")  # 9 cut points: p10 … p90
    return cuts[0] if q <= 0.1 else cuts[-1]


class EstimateService:
    def __init__(self, pool: AsyncConnectionPool[Any], max_cost_per_run_usd: float) -> None:
        self.pool = pool
        self.max_cost = max_cost_per_run_usd

    async def _history(self, mode: Mode, cm: CostModel) -> tuple[int, dict[str, TaskUsage], dict[str, float]]:
        """Recent finished runs of ``mode``: per task the per-run sums, and median latency (ms) per model."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                """WITH recent AS (
                       SELECT id FROM runs
                       -- a quick run usually rests at awaiting_triage: its analysis and matching are done
                       WHERE mode = %s
                         AND status IN ('done', 'rejected', 'stopped', 'awaiting_triage', 'awaiting_approval')
                       ORDER BY created_at DESC LIMIT %s)
                   SELECT e.run_id, e.data->>'task' AS task, count(*) AS calls,
                          sum((e.data->>'input_tokens')::int) AS input_tokens,
                          sum((e.data->>'output_tokens')::int) AS output_tokens
                   FROM run_events e JOIN recent r ON r.id = e.run_id
                   WHERE e.type = 'llm_called'
                   GROUP BY e.run_id, e.data->>'task'""",
                (mode, cm.history_runs),
            )
            rows = await cur.fetchall()
            cur = await conn.execute(
                """SELECT (e.data->>'provider') || ':' || (e.data->>'model') AS model_id,
                          percentile_cont(0.5) WITHIN GROUP (ORDER BY (e.data->>'latency_ms')::float) AS ms
                   FROM run_events e
                   WHERE e.type = 'llm_called' AND e.ts > now() - interval '30 days'
                   GROUP BY 1"""
            )
            latency = {r["model_id"]: float(r["ms"]) for r in await cur.fetchall()}
        runs = {r["run_id"] for r in rows}
        per_task: dict[str, dict[str, list[float]]] = {}
        for r in rows:
            t = per_task.setdefault(r["task"], {"calls": [], "in": [], "out": []})
            t["calls"].append(float(r["calls"]))
            t["in"].append(float(r["input_tokens"] or 0))
            t["out"].append(float(r["output_tokens"] or 0))
        usage: dict[str, TaskUsage] = {}
        for task, t in per_task.items():
            missing = len(runs) - len(
                t["calls"]
            )  # runs where the task was never called (e.g. guardrail_check)
            usage[task] = TaskUsage(
                calls=t["calls"] + [0.0] * missing,
                input_tokens=t["in"] + [0.0] * missing,
                output_tokens=t["out"] + [0.0] * missing,
            )
        return len(runs), usage, latency

    async def estimate(
        self, mode: Mode = "full", profile: str | None = None, overrides: Mapping[str, str] | None = None
    ) -> dict[str, Any]:
        """Raises ``ConfigError`` for an unknown profile or a bad override, exactly as ``POST /runs`` (→ 422)."""
        cfg, cm = get_models_config(), get_cost_model()
        active = check_model_choice(profile, overrides)
        tasks = cfg.effective_tasks(active, overrides)
        n_runs, history, latency_ms = await self._history(mode, cm)
        from_history = n_runs >= cm.min_history_runs

        rows: list[dict[str, Any]] = []
        totals = {"low": 0.0, "expected": 0.0, "high": 0.0}
        duration = 0.0
        for task in cm.modes[mode]:
            model_id = tasks[task].model
            spec = cfg.spec_for(model_id)
            if spec is None:  # cannot happen after check_model_choice; keeps the arithmetic honest if it did
                raise ConfigError(f"{task} / {model_id}: model not in the catalog of config/models.yaml")
            prior: TaskPrior = cm.tasks[task]
            hist = history.get(task, NEVER_CALLED) if from_history else None
            if hist is not None:
                calls = statistics.median(hist.calls)
                tin, tout = hist.input_tokens, hist.output_tokens
                points = {
                    "low": (_quantile(tin, 0.1), _quantile(tout, 0.1)),
                    "expected": (statistics.median(tin), statistics.median(tout)),
                    "high": (_quantile(tin, 0.9), _quantile(tout, 0.9)),
                }
                source = "history"
            else:
                calls = prior.calls
                base_in, base_out = prior.calls * prior.input_tokens, prior.calls * prior.output_tokens
                lo, hi = PRIOR_RANGE
                points = {
                    "low": (base_in * lo, base_out * lo),
                    "expected": (base_in, base_out),
                    "high": (base_in * hi, base_out * hi),
                }
                source = "prior"
            costs = {k: compute_cost(spec, int(i), int(o)) for k, (i, o) in points.items()}
            per_call_s = latency_ms[model_id] / 1000 if model_id in latency_ms else prior.latency_s
            task_s = calls * per_call_s
            duration += task_s
            for k in totals:
                totals[k] += costs[k]
            rows.append(
                {
                    "task": task,
                    "model": model_id,
                    "calls": round(calls, 2),
                    "input_tokens": int(points["expected"][0]),
                    "output_tokens": int(points["expected"][1]),
                    "cost_usd": round(costs["expected"], 4),
                    "duration_s": round(task_s, 1),
                    "source": source,
                }
            )
        cost = {k: round(v, 4) for k, v in totals.items()}
        notes: list[str] = []
        if not from_history:
            notes.append(
                f"based on typical token counts (config/cost_model.yaml): fewer than {cm.min_history_runs} "
                f"finished {mode} runs so far"
            )
        if self.max_cost and cost["high"] > self.max_cost:
            notes.append(
                f"a long offer may reach the per-run limit of ${self.max_cost:.2f} (MAX_COST_PER_RUN_USD); "
                "the run then stops with an error you can retry"
            )
        return {
            "mode": mode,
            "model_profile": active,
            "cost_usd": cost,
            "duration_s": round(duration, 1),
            "based_on_runs": n_runs if from_history else 0,
            "over_budget": bool(self.max_cost and cost["high"] > self.max_cost),
            "tasks": rows,
            "notes": notes,
        }
