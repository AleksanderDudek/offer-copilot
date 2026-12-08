"""SLO targets, alert rules and the cost model (``config/slo.yaml``, ``config/alerts.yaml``,
``config/cost_model.yaml``): validated models, loaded once, checked at start-up (specs/008)."""

from __future__ import annotations

import logging
import operator
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.config import ROOT

log = logging.getLogger("app.slo")

Op = Literal["<", "<=", ">", ">="]
OPS: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}

# Values GET /metrics/summary computes; targets and rules may refer only to these.
METRICS = frozenset(
    {
        "time_to_first_event_p95_s",
        "time_to_decision_p50_s",
        "time_to_decision_p95_s",
        "cost_per_run_p50_usd",
        "cost_per_run_p95_usd",
        "run_error_rate",
        "llm_fallback_rate",
        "reviewer_fail_rate",
        "guardrail_hits_per_run",
    }
)


class SloConfigError(ValueError):
    """An invalid SLO / alerts / cost-model file; the message names the file and the field."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _known_metric(metric: str) -> str:
    if metric not in METRICS:
        raise ValueError(f"unknown metric {metric!r} (known: {', '.join(sorted(METRICS))})")
    return metric


class Target(_Strict):
    metric: str
    op: Op
    target: float
    description: str = ""

    @model_validator(mode="after")
    def _metric(self) -> Target:
        _known_metric(self.metric)
        return self

    def met(self, value: float | None) -> bool | None:
        return None if value is None else OPS[self.op](value, self.target)


class SloConfig(_Strict):
    version: int = 1
    targets: list[Target] = Field(default_factory=list)
    node_latency_ms: dict[str, int] = Field(default_factory=dict)


class AlertRule(_Strict):
    name: str
    metric: str
    op: Op
    threshold: float
    severity: Literal["info", "warning", "critical"] = "warning"
    message: str

    @model_validator(mode="after")
    def _metric(self) -> AlertRule:
        _known_metric(self.metric)
        return self

    def fires(self, value: float | None) -> bool:
        return value is not None and OPS[self.op](value, self.threshold)


class AlertsConfig(_Strict):
    version: int = 1
    rules: list[AlertRule] = Field(default_factory=list)


class TaskPrior(_Strict):
    calls: float = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    latency_s: float = Field(ge=0)


class CostModel(_Strict):
    version: int = 1
    history_runs: int = Field(default=50, ge=1)
    min_history_runs: int = Field(default=3, ge=1)
    modes: dict[Literal["quick", "full"], list[str]]
    tasks: dict[str, TaskPrior]

    @model_validator(mode="after")
    def _tasks_have_priors(self) -> CostModel:
        absent = [m for m in ("quick", "full") if m not in self.modes]
        if absent:
            raise ValueError(f"modes must list the tasks of both run modes; missing: {absent}")
        for mode, tasks in self.modes.items():
            missing = [t for t in tasks if t not in self.tasks]
            if missing:
                raise ValueError(f"modes.{mode} names tasks without a prior: {missing}")
        return self


def _load[M: BaseModel](model: type[M], path: Path) -> M:
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return model.model_validate(data)
    except FileNotFoundError as exc:
        raise SloConfigError(f"{path}: file not found") from exc
    except yaml.YAMLError as exc:
        raise SloConfigError(f"{path}: not valid YAML: {exc}") from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "(top level)"
        raise SloConfigError(f"{path}: {where}: {first['msg']}") from exc


def load_slo_config(path: Path | None = None) -> SloConfig:
    return _load(SloConfig, path or ROOT / "config" / "slo.yaml")


def load_alerts_config(path: Path | None = None) -> AlertsConfig:
    return _load(AlertsConfig, path or ROOT / "config" / "alerts.yaml")


def load_cost_model(path: Path | None = None) -> CostModel:
    return _load(CostModel, path or ROOT / "config" / "cost_model.yaml")


@lru_cache(maxsize=1)
def get_slo_config() -> SloConfig:
    return load_slo_config()


@lru_cache(maxsize=1)
def get_alerts_config() -> AlertsConfig:
    return load_alerts_config()


@lru_cache(maxsize=1)
def get_cost_model() -> CostModel:
    return load_cost_model()


def validate_all() -> None:
    """Start-up check: every file loads and agrees with the rest of the configuration (raises ``SloConfigError``
    naming the file and field): cost-model tasks exist in ``config/models.yaml``, latency budgets name real nodes."""
    from agentkit.llm.config import get_models_config
    from app.graph.builder import NODES

    check_consistency(get_slo_config(), get_cost_model(), set(get_models_config().tasks), set(NODES))
    get_alerts_config()


def check_consistency(slo: SloConfig, cost: CostModel, model_tasks: set[str], nodes: set[str]) -> None:
    unknown_tasks = sorted(set(cost.tasks) - model_tasks)
    if unknown_tasks:
        raise SloConfigError(
            f"config/cost_model.yaml: tasks: {unknown_tasks} are not tasks in config/models.yaml"
        )
    unknown_nodes = sorted(set(slo.node_latency_ms) - nodes)
    if unknown_nodes:
        raise SloConfigError(
            f"config/slo.yaml: node_latency_ms: {unknown_nodes} are not graph nodes (known: {sorted(nodes)})"
        )


def node_budget_ms(node: str) -> int | None:
    """The node's latency budget, or ``None`` when it has none or ``slo.yaml`` cannot be read (outside the API,
    e.g. in evals, a broken file must not fail a run that already paid for its model calls)."""
    try:
        return get_slo_config().node_latency_ms.get(node)
    except SloConfigError as exc:
        log.warning("latency budgets unavailable", extra={"error": str(exc)[:300]})
        return None
