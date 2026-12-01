from pathlib import Path

from app.config import ROOT, Settings


def test_defaults_point_inside_repo() -> None:
    s = Settings(_env_file=None)
    assert s.models_config_path == ROOT / "config" / "models.yaml"
    assert s.mcp_transport == "stdio"


def test_allowed_domains_parsing() -> None:
    s = Settings(_env_file=None, offers_allowed_domains=" JustJoin.it , ,pracuj.pl")
    assert s.allowed_domains == ["justjoin.it", "pracuj.pl"]


def test_profile_dir_falls_back_to_example(tmp_path: Path) -> None:
    example = tmp_path / "example"
    example.mkdir()
    s = Settings(_env_file=None, profile_dir=tmp_path / "missing", profile_example_dir=example)
    assert s.effective_profile_dir == example
    real = tmp_path / "real"
    real.mkdir()
    (real / "cv.md").write_text("# CV")
    s2 = Settings(_env_file=None, profile_dir=real, profile_example_dir=example)
    assert s2.effective_profile_dir == real
