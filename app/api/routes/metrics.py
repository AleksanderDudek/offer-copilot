"""Operations summary: cost, latency, SLOs, alerts and the latest evaluation results (specs/008)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.api.deps import Guard, Metrics

router = APIRouter(tags=["metrics"], dependencies=[Guard])


@router.get("/metrics/summary")
async def metrics_summary(metrics: Metrics, days: int = Query(default=7, ge=1, le=90)) -> dict[str, Any]:
    """Runs by status, cost per run, time to the first decision point, per task × model calls / cost / latency /
    fallback rate, node latency against its budget, reviewer failure rate, guardrail hits; SLO targets
    (`config/slo.yaml`) with `met`, the alerts that fire (`config/alerts.yaml`) and the latest eval results."""
    return await metrics.summary(days)
