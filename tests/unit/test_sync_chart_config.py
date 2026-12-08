"""specs/014 AC6: the chart carries the repository's configuration unchanged, and the sync script finds drift."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import sync_chart_config as s


def test_the_chart_carries_every_config_file_unchanged() -> None:
    assert s.drift() == []
    assert {p.name for p in s.TARGET.glob("*.yaml")} == {p.name for p in s.SOURCE.glob("*.yaml")}


def test_check_names_each_kind_of_drift_and_sync_repairs_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src, dst = tmp_path / "config", tmp_path / "chart"
    src.mkdir()
    dst.mkdir()
    (src / "models.yaml").write_text("a: 1\n")
    (src / "new.yaml").write_text("b: 2\n")
    (dst / "models.yaml").write_text("a: 0\n")
    (dst / "gone.yaml").write_text("c: 3\n")
    argv = ["--source", str(src), "--target", str(dst)]
    assert s.main(["--check", *argv]) == 1
    err = capsys.readouterr().err
    assert "missing in the chart: new.yaml" in err
    assert "not in config/: gone.yaml" in err
    assert "differs: models.yaml" in err
    assert s.main(argv) == 0
    assert s.main(["--check", *argv]) == 0
    assert sorted(p.name for p in dst.iterdir()) == ["models.yaml", "new.yaml"]
    assert (dst / "models.yaml").read_text() == "a: 1\n"
