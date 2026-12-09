"""Eval gate (evals/gate.py): path resolution, result selection, bounds, exit codes, baseline update."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from evals import gate
from evals.common import load_golden

CHUNKING = {
    "kind": "chunking",
    "meta": {"embeddings": "hash:256", "max_chars": 800},
    "rows": [{"strategy": "fixed", "mrr@5": 0.85}, {"strategy": "semantic", "mrr@5": 0.76}],
}
BASELINE = {
    "kind": "chunking",
    "where": {"meta.embeddings": "hash:256"},
    "tolerance": 0.05,
    "checks": [
        {"metric": "rows[strategy=semantic].mrr@5", "min": 0.7},
        {"metric": "meta.max_chars", "max": 800},
    ],
}


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    results, baselines = tmp_path / "results", tmp_path / "baseline"
    results.mkdir()
    baselines.mkdir()
    monkeypatch.setattr(gate, "RESULTS", results)
    monkeypatch.setattr(gate, "BASELINES", baselines)
    return results, baselines


def put(directory: Path, name: str, data: dict[str, Any]) -> None:
    (directory / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")


def test_resolve_paths_and_list_selection() -> None:
    assert gate.resolve(CHUNKING, "rows[strategy=semantic].mrr@5") == 0.76
    assert gate.resolve(CHUNKING, "meta.embeddings") == "hash:256"
    assert gate.resolve(CHUNKING, "rows[strategy=missing].mrr@5") is None
    assert gate.resolve(CHUNKING, "meta.nothing.deeper") is None


def test_newest_matching_result_wins(dirs: tuple[Path, Path]) -> None:
    results, _ = dirs
    put(results, "20261201T000000Z-chunking", {**CHUNKING, "created_at": "20261201T000000Z"})
    other = {
        **CHUNKING,
        "created_at": "20261202T000000Z",
        "meta": {"embeddings": "fastembed", "max_chars": 800},
    }
    put(results, "20261202T000000Z-chunking", other)
    picked = gate.newest(gate.load_results(None), BASELINE)
    assert (
        picked is not None and picked["created_at"] == "20261201T000000Z"
    )  # the newer one is another config
    assert gate.newest(gate.load_results("20261202T000000Z"), BASELINE) is None


def test_matches_is_what_newest_uses() -> None:
    """The SDLC report's eval trend picks results with ``matches`` (specs/016 AC5): it must be the gate's rule."""
    same = {**CHUNKING, "created_at": "20261201T000000Z"}
    other_config = {**same, "meta": {"embeddings": "fastembed", "max_chars": 800}}
    private = {**same, "meta": {**same["meta"], "private": True}}
    other_kind = {**same, "kind": "golden"}
    assert gate.matches(same, BASELINE)
    assert not any(gate.matches(r, BASELINE) for r in (other_config, private, other_kind))
    for r in (same, other_config, private, other_kind):
        assert (gate.newest([r], BASELINE) is r) == gate.matches(r, BASELINE)


def test_gate_passes_fails_and_requires(dirs: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
    results, baselines = dirs
    put(baselines, "chunking", BASELINE)
    assert gate.main([]) == 0  # nothing to compare: skipped
    assert gate.main(["--require", "chunking"]) == 1
    put(results, "20261201T000000Z-chunking", {**CHUNKING, "created_at": "20261201T000000Z"})
    assert gate.main(["--require", "chunking"]) == 0
    worse = json.loads(json.dumps(CHUNKING))
    worse["rows"][1]["mrr@5"] = 0.6
    put(results, "20261202T000000Z-chunking", {**worse, "created_at": "20261202T000000Z"})
    assert gate.main([]) == 1
    assert "❌" in capsys.readouterr().out


def test_update_moves_bounds_with_tolerance(dirs: tuple[Path, Path]) -> None:
    results, baselines = dirs
    put(baselines, "chunking", BASELINE)
    put(results, "20261201T000000Z-chunking", {**CHUNKING, "created_at": "20261201T000000Z"})
    assert gate.main(["--update"]) == 0
    checks = json.loads((baselines / "chunking.json").read_text(encoding="utf-8"))["checks"]
    assert checks[0]["min"] == pytest.approx(0.71) and checks[1]["max"] == pytest.approx(800.05)


def test_step_summary_is_written(
    dirs: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    put(dirs[1], "chunking", BASELINE)
    gate.main([])
    assert "## Eval gate" in summary.read_text(encoding="utf-8")


def test_the_smoke_baseline_matches_a_smoke_run_and_the_full_one_does_not() -> None:
    """specs/012 AC1: the PR gate's three-case run is judged by golden-smoke.json, never by the full-set baseline,
    and a full run never stands in for the smoke."""
    smoke = json.loads((gate.BASELINES / "golden-smoke.json").read_text(encoding="utf-8"))
    full = json.loads((gate.BASELINES / "golden.json").read_text(encoding="utf-8"))
    ids = smoke["where"]["meta.only"]
    assert ids == sorted(ids) and len(ids) == 3
    assert set(ids) <= {c.id for c in load_golden()}, "every smoke id is a public golden case"
    meta = {"profile": "cheap", "retrieval_mode": "graph", "judge": True, "private": False}
    smoke_run = {"kind": "golden", "created_at": "2", "meta": {**meta, "only": ids}}
    full_run = {"kind": "golden", "created_at": "1", "meta": {**meta, "profile": None, "only": None}}
    assert gate.newest([smoke_run, full_run], smoke) == smoke_run
    assert gate.newest([smoke_run, full_run], full) == full_run
    assert gate.newest([full_run], smoke) is None
    cases = next(c for c in full["checks"] if c["metric"] == "aggregate.cases")
    assert cases["min"] >= 14
