"""specs/012 AC1–AC2: the golden set is well formed; private cases load only on request and their results stay
out of the repository and out of the gate."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.config import ROOT
from evals import common, gate
from evals.common import GOLDEN_DIR, load_golden

STATUSES = {"direct", "transferable", "missing"}

CASE = """id: {id}
title: A case
language: en
offer_text: |
  Python developer. Requirements: Python.
expected:
  required: [Python]
  statuses:
    Python: direct
"""


def test_golden_set_covers_the_target_offers_and_is_well_formed() -> None:
    cases = load_golden()
    assert len(cases) >= 14
    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids))
    for c in cases:
        scored = set(c.required) | set(c.nice_to_have)
        assert c.required, c.id
        assert set(c.statuses) <= scored, (c.id, set(c.statuses) - scored)
        assert set(c.statuses.values()) <= STATUSES, c.id
        assert not set(c.optional) & set(c.statuses), (c.id, "an optional skill is never scored")
        assert c.offer_text.strip() and c.language in {"en", "pl"}
        assert set(c.gaps) <= {s for s, v in c.statuses.items() if v == "missing"}, c.id


def test_private_cases_load_only_on_request(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(CASE.format(id="public-one"), encoding="utf-8")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "b.yaml").write_text(CASE.format(id="real-offer"), encoding="utf-8")
    assert [c.id for c in load_golden(tmp_path)] == ["public-one"]
    assert [c.id for c in load_golden(tmp_path, private=True)] == ["public-one", "real-offer"]


def test_duplicate_ids_are_refused(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(CASE.format(id="same"), encoding="utf-8")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "b.yaml").write_text(CASE.format(id="same"), encoding="utf-8")
    with pytest.raises(ValueError, match="same"):
        load_golden(tmp_path, private=True)


def test_private_results_are_saved_apart_and_kept_out_of_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(common, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(common, "write_report", lambda: None)
    public = common.save("golden", {"private": False}, {"aggregate": {}})
    private = common.save("golden", {"private": True}, {"aggregate": {}})
    assert public.parent == tmp_path / "results"
    assert private.parent == tmp_path / "results" / "private"
    for path in ("evals/golden/private/x.yaml", "evals/results/private/x.json"):
        ignored = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT, check=False)
        assert ignored.returncode == 0, f"{path} is not git-ignored"


def test_a_private_run_never_stands_in_for_the_baseline() -> None:
    baseline: dict[str, Any] = {"kind": "golden", "checks": [{"metric": "aggregate.grounding", "min": 0.9}]}
    private = {
        "kind": "golden",
        "created_at": "2",
        "meta": {"private": True},
        "aggregate": {"grounding": 1.0},
    }
    public = {"kind": "golden", "created_at": "1", "meta": {}, "aggregate": {"grounding": 0.95}}
    assert gate.newest([private, public], baseline) == public
    assert gate.newest([private], baseline) is None


def test_every_golden_file_is_yaml_in_the_public_folder() -> None:
    assert all(p.suffix == ".yaml" for p in GOLDEN_DIR.iterdir() if p.is_file())
    json.dumps([c.id for c in load_golden()])  # ids are plain strings
