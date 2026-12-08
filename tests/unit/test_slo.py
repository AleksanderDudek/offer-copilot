"""SLO targets, alert rules and the cost model: the committed files load; mistakes name the file and field and
stop the app at start-up (specs/008 AC6, AC7)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import pytest

import app.slo as slo_module
from agentkit.llm.config import get_models_config
from app.config import Settings
from app.graph.builder import NODES
from app.graph.nodes import common
from app.slo import (
    AlertRule,
    SloConfigError,
    Target,
    check_consistency,
    load_alerts_config,
    load_cost_model,
    load_slo_config,
    node_budget_ms,
    validate_all,
)


def test_committed_configs_load() -> None:
    slo, alerts, cost = load_slo_config(), load_alerts_config(), load_cost_model()
    assert slo.targets and slo.node_latency_ms["writer"] > 0
    assert {r.name for r in alerts.rules} >= {"run_cost_high", "fallbacks_frequent"}
    assert set(cost.modes["quick"]) < set(cost.modes["full"])
    assert "writing" not in cost.modes["quick"]


def test_targets_and_rules_evaluate() -> None:
    t = Target(metric="cost_per_run_p95_usd", op="<=", target=0.5)
    assert t.met(0.4) is True and t.met(0.6) is False and t.met(None) is None
    r = AlertRule(name="x", metric="llm_fallback_rate", op=">", threshold=0.2, message="m")
    assert r.fires(0.3) and not r.fires(0.2) and not r.fires(None)


@pytest.mark.parametrize(
    ("loader", "text", "expected"),
    [
        (load_slo_config, "targets:\n  - {metric: nope, op: '<', target: 1}\n", "targets.0"),
        (
            load_alerts_config,
            "rules:\n  - {name: a, metric: run_error_rate, op: '=', threshold: 1, message: m}\n",
            "op",
        ),
        (load_cost_model, "modes: {quick: [matching], full: [matching]}\ntasks: {}\n", "prior"),
        (load_cost_model, "modes: {quick: [matching]}\ntasks: {}\n", "missing: ['full']"),
        (load_slo_config, "targets: [\n", "not valid YAML"),
    ],
)
def test_mistakes_name_file_and_field(loader, text: str, expected: str, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "bad.yaml"
    path.write_text(text)
    with pytest.raises(SloConfigError, match=r"bad\.yaml") as err:
        loader(path)
    assert expected in str(err.value)


def test_committed_configs_agree_with_models_and_graph() -> None:
    validate_all()


def test_cross_file_mistakes_are_named(tmp_path: Path) -> None:
    cost = load_cost_model()
    slo = load_slo_config()
    tasks, nodes = set(get_models_config().tasks), set(NODES)
    with pytest.raises(SloConfigError, match=r"cost_model\.yaml.*'writting'.*models\.yaml"):
        bad = cost.model_copy(update={"tasks": {**cost.tasks, "writting": cost.tasks["writing"]}})
        check_consistency(slo, bad, tasks, nodes)
    with pytest.raises(SloConfigError, match=r"slo\.yaml: node_latency_ms: \['writter'\]"):
        check_consistency(slo.model_copy(update={"node_latency_ms": {"writter": 5}}), cost, tasks, nodes)


async def test_app_refuses_to_start_with_a_broken_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import create_app

    def broken() -> Any:
        raise SloConfigError("config/cost_model.yaml: modes: missing ['full']")

    monkeypatch.setattr(slo_module, "get_cost_model", broken)
    app = create_app(Settings(database_url="postgresql://nobody@127.0.0.1:1/none", log_json=False))
    with pytest.raises(SloConfigError, match="cost_model"):
        async with app.router.lifespan_context(app):
            pass


def test_budget_lookup_survives_a_broken_file(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise SloConfigError("config/slo.yaml: not valid YAML")

    monkeypatch.setattr(slo_module, "get_slo_config", broken)
    assert node_budget_ms("writer") is None


async def test_node_over_its_budget_logs_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(common, "node_budget_ms", lambda node: 1 if node == "slow" else None)

    @common.traced("slow")
    async def slow(state: Any, runtime: Any) -> dict[str, Any]:
        await asyncio.sleep(0.02)
        return {}

    with caplog.at_level(logging.WARNING):
        await slow({"input": "x"}, None)
    hit = next(r for r in caplog.records if r.getMessage() == "node over latency budget")
    assert hit.node == "slow" and hit.budget_ms == 1 and hit.ms >= 20  # type: ignore[attr-defined]
