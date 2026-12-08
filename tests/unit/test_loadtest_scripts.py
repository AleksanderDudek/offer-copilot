"""specs/012 AC7: every k6 scenario declares the thresholds the spec names, each threshold watches a request the
scenarios actually tag, and the runner passes the API key by name only."""

from __future__ import annotations

import re

import pytest

from app.config import ROOT

LOADTEST = ROOT / "loadtest"
COMMON = (LOADTEST / "common.js").read_text(encoding="utf-8")

EXPECTED = {
    "runs": {
        "POST /runs": "p(95)<500",
        "POST /runs/{id}/resume": "p(95)<500",
        "run to approval": "p(95)<${RUN_BUDGET_MS}",
    },
    "graphql": {"graphql runs": "p(95)<500", "graphql run": "p(95)<500"},
    "sse": {"SSE replay": "p(95)<1000"},
}


def thresholds(source: str) -> dict[str, str]:
    """``http_req_duration{name:<tag>}`` → its expression (a tag may itself hold braces: ``/runs/{id}/resume``)."""
    return {
        m.group(1): m.group(2)
        for m in re.finditer(r'"http_req_duration\{name:(.+?)\}":\s*\[[`"]([^`"]+)[`"]\]', source)
    }


def tagged(source: str) -> set[str]:
    """Request names a script tags: ``tags: { name: "…" }``, and a name passed to the shared helpers (``follow``,
    ``query``) as their string argument after the first."""
    names = set(re.findall(r'tags:\s*\{\s*name:\s*"([^"]+)"', source))
    names |= set(re.findall(r'(?:follow|query)\(.*,\s*"([^"]+)"(?:,\s*[^)"]*)?\);', source))
    return names


def test_failed_requests_stay_under_one_percent_everywhere() -> None:
    assert re.search(r'FAILED = \{ http_req_failed: \["rate<0\.01"\] \}', COMMON)
    for scenario in EXPECTED:
        assert "...FAILED" in (LOADTEST / f"{scenario}.js").read_text(encoding="utf-8"), scenario


@pytest.mark.parametrize("scenario", sorted(EXPECTED))
def test_each_scenario_declares_the_latency_thresholds(scenario: str) -> None:
    source = (LOADTEST / f"{scenario}.js").read_text(encoding="utf-8")
    assert thresholds(source) == EXPECTED[scenario]
    # a threshold on a request nobody tags would pass on no data
    assert set(EXPECTED[scenario]) <= tagged(source) | tagged(COMMON)


def test_the_runner_passes_the_key_by_name_and_no_script_holds_one() -> None:
    runner = (LOADTEST / "run.sh").read_text(encoding="utf-8")
    assert "-e LOAD_API_KEY " in runner and "LOAD_API_KEY=" not in runner.replace("export LOAD_API_KEY=", "")
    assert "KEY = __ENV.LOAD_API_KEY" in COMMON
    for path in LOADTEST.glob("*.*"):
        assert not re.search(r"\b[0-9a-f]{32,}\b", path.read_text(encoding="utf-8")), (
            f"{path.name} holds a key"
        )


def test_k6_runs_a_pinned_image() -> None:
    runner = (LOADTEST / "run.sh").read_text(encoding="utf-8")
    assert re.search(r"grafana/k6:\$\{K6_VERSION:-\d+\.\d+\.\d+\}", runner)
