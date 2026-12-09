import re
from pathlib import Path

from app.config import ROOT, Settings
from retrieval.azure.settings import AzureSettings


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


def _documented_env_names() -> set[str]:
    """Variable names `.env.example` documents, set or commented out (`NAME=` / `# NAME=`)."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    return set(re.findall(r"^(?:# ?)?([A-Z][A-Z0-9_]*)=", text, flags=re.MULTILINE))


def test_env_example_documents_every_azure_setting() -> None:
    documented = _documented_env_names()
    expected = {name.upper() for name in AzureSettings.model_fields}
    expected |= {
        "BLOB_STORE",
        "MODEL_PROVIDERS",
        "RETRIEVAL_BACKEND",
        "DOCUMENT_PARSERS",
        "AZURE_SEARCH_INDEX",
    }
    expected |= {"AZURE_AI_ENDPOINT", "AZURE_AI_API_KEY", "AZURE_TOKEN_CREDENTIALS", "EXTRAS"}
    assert expected <= documented, sorted(expected - documented)


def test_env_example_sets_no_azure_secret() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in ("AZURE_AI_API_KEY", "AZURE_SEARCH_API_KEY", "AZURE_DOCUMENT_INTELLIGENCE_KEY"):
        assert re.search(rf"^(?:# ?)?{name}=$", text, flags=re.MULTILINE), name
    assert re.search(r"^(?:# ?)?AZURE_STORAGE_CONNECTION_STRING=$", text, flags=re.MULTILINE)
