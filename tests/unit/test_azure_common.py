"""The Azure extra, its settings, the credential rule and the start-up check of the backends (specs/015 T1:
AC15, AC16). The dev group installs the SDKs, so "extra absent" is an import blocker on ``azure``."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from collections.abc import Iterator
from importlib.abc import MetaPathFinder
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from app.config import ROOT, Settings
from retrieval.azure.common import (
    AzureSdkMissingError,
    auth_mode,
    credential_for,
    credential_for_async,
    require_sdk,
)
from retrieval.azure.settings import AzureSettings
from retrieval.backends import ALL_BACKENDS, BackendConfigError, validate_backends
from retrieval.config import RetrievalEnv


class BlockAzure(MetaPathFinder):
    """Imports of ``azure`` and ``azure.*`` fail, as without the extra."""

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> None:
        if name == "azure" or name.startswith("azure."):
            raise ImportError(f"No module named {name!r} (blocked: the azure extra is absent)")
        return None


@pytest.fixture
def no_azure_sdk(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in [m for m in sys.modules if m == "azure" or m.startswith("azure.")]:
        monkeypatch.delitem(sys.modules, name)
    blocker = BlockAzure()
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        sys.meta_path.remove(blocker)


def azure_settings(**values: Any) -> AzureSettings:
    return AzureSettings(_env_file=None, **values)  # type: ignore[call-arg]


def test_a_missing_sdk_names_the_extra(no_azure_sdk: None) -> None:
    with pytest.raises(AzureSdkMissingError, match=r"uv sync --extra azure"):
        require_sdk("Blob Storage", "azure.storage.blob.aio")
    with pytest.raises(BackendConfigError, match=r"BLOB_STORE=azure.*uv sync --extra azure"):
        validate_backends(
            ("blob_store",),
            blob_store="azure",
            azure=azure_settings(azure_storage_container="uploads", azure_storage_account_url="https://a"),
        )


def test_the_default_backends_need_no_sdk(no_azure_sdk: None) -> None:
    assert validate_backends(ALL_BACKENDS) == {"blob_store": "local", "parsers": "builtin", "search": "pg"}
    assert not [m for m in sys.modules if m == "azure" or m.startswith("azure.")]


def test_a_key_gives_a_key_credential_and_none_gives_entra_id() -> None:
    from azure.core.credentials import AzureKeyCredential
    from azure.identity import DefaultAzureCredential

    key = credential_for(SecretStr(" k-123 "))
    assert isinstance(key, AzureKeyCredential) and key.key == "k-123"
    assert isinstance(credential_for(None), DefaultAzureCredential)
    assert isinstance(credential_for(SecretStr("   ")), DefaultAzureCredential)  # a blank key is no key
    assert (
        auth_mode(SecretStr("k")) == "key"
        and auth_mode(None) == "entra"
        and auth_mode(SecretStr("")) == "entra"
    )


async def test_async_clients_get_the_async_credential() -> None:
    from azure.core.credentials import AzureKeyCredential
    from azure.identity.aio import DefaultAzureCredential

    assert isinstance(credential_for_async(SecretStr("k")), AzureKeyCredential)
    cred = credential_for_async(None)
    assert isinstance(cred, DefaultAzureCredential)
    await cred.close()


def test_settings_keep_keys_secret_and_read_empty_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AZURE_SEARCH_API_KEY", "")
    monkeypatch.setenv("AZURE_DOCUMENT_INTELLIGENCE_KEY", "di-secret-value")
    monkeypatch.setenv("AZURE_STORAGE_CONNECTION_STRING", "AccountKey=conn-secret-value")
    s = azure_settings()
    assert s.azure_search_api_key is None  # empty = Entra ID, not an empty key
    assert s.azure_document_intelligence_key is not None
    text = repr(s) + str(s.model_dump())
    assert "di-secret-value" not in text and "conn-secret-value" not in text


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({}, "AZURE_STORAGE_CONTAINER"),
        (
            {"azure_storage_container": "uploads"},
            "AZURE_STORAGE_ACCOUNT_URL.*AZURE_STORAGE_CONNECTION_STRING",
        ),
    ],
)
def test_blob_store_azure_without_its_settings_is_refused(values: dict[str, str], message: str) -> None:
    with pytest.raises(BackendConfigError, match=message):
        validate_backends(("blob_store",), blob_store="azure", azure=azure_settings(**values))


def test_the_start_up_log_names_the_auth_mode_never_the_key() -> None:
    conn = "DefaultEndpointsProtocol=https;AccountName=a;AccountKey=c2VjcmV0LWtleQ=="
    by_key = validate_backends(
        ("blob_store",),
        blob_store="azure",
        azure=azure_settings(azure_storage_container="uploads", azure_storage_connection_string=conn),
    )
    by_entra = validate_backends(
        ("blob_store",),
        blob_store="azure",
        azure=azure_settings(azure_storage_container="uploads", azure_storage_account_url="https://a.blob"),
    )
    assert by_key == {"blob_store": "azure (key)"} and by_entra == {"blob_store": "azure (entra)"}
    assert "c2VjcmV0" not in json.dumps(by_key)
    with pytest.raises(BackendConfigError, match="local or azure"):
        validate_backends(("blob_store",), blob_store="s3")
    assert validate_backends((), blob_store="s3") == {}  # a process checks only what it uses


async def test_the_api_stops_at_start_up_naming_the_missing_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import create_app

    monkeypatch.setattr("retrieval.backends.get_azure_settings", azure_settings)
    app = create_app(Settings(_env_file=None, blob_store="azure"))  # type: ignore[call-arg]
    with pytest.raises(BackendConfigError, match="AZURE_STORAGE_CONTAINER"):
        async with app.router.lifespan_context(app):
            pass


def test_an_mcp_server_stops_before_serving_naming_the_missing_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mcp_servers import common
    from mcp_servers.offers import server

    monkeypatch.setattr(common, "get_settings", lambda: Settings(_env_file=None, blob_store="azure"))  # type: ignore[call-arg]
    monkeypatch.setattr("retrieval.backends.get_azure_settings", azure_settings)
    monkeypatch.setattr(sys, "argv", ["mcp-offers"])
    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        with pytest.raises(SystemExit, match=r"mcp-offers: .*AZURE_STORAGE_CONTAINER"):
            common.run(server.mcp, 8101, backends=("blob_store", "parsers"))
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])


def test_the_azure_loggers_stay_at_warning() -> None:
    """The SDK's HTTP policy logs request URLs at INFO; a blob URL holds the uploaded file's name."""
    from agentkit.tracing import setup_logging

    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    try:
        setup_logging("INFO", as_json=True)
        policy = logging.getLogger("azure.core.pipeline.policies.http_logging_policy")
        assert policy.getEffectiveLevel() == logging.WARNING
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])


def test_the_default_setup_loads_no_azure_module() -> None:
    """A fresh interpreter without the SDK imports the API and every MCP server and checks the default backends."""
    code = """
import sys
from importlib.abc import MetaPathFinder

class Block(MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == "azure" or name.startswith("azure."):
            raise ImportError(name)

sys.meta_path.insert(0, Block())
from app.config import Settings
from app.main import create_app
import mcp_servers.offers.server, mcp_servers.profile_kb.server, mcp_servers.tracker.server
import mcp_servers.legacy_ats.server
from retrieval.backends import ALL_BACKENDS, validate_backends
create_app(Settings(_env_file=None))
assert validate_backends(ALL_BACKENDS) == {"blob_store": "local", "parsers": "builtin", "search": "pg"}
loaded = sorted(m for m in sys.modules if m == "azure" or m.startswith("azure."))
assert not loaded, loaded
print("ok")
"""
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().endswith("ok")


def test_settings_read_the_repository_env_from_any_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Like ``app.config``: an MCP server or script started from another directory sees the same ``.env``."""
    for name in ("AZURE_SEARCH_ENDPOINT", "DOCUMENT_PARSERS"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        "AZURE_SEARCH_ENDPOINT=https://from-another-directory.search.windows.net\nDOCUMENT_PARSERS=from-another-directory\n"
    )
    monkeypatch.chdir(tmp_path)
    assert AzureSettings.model_config["env_file"] == RetrievalEnv.model_config["env_file"] == ROOT / ".env"
    assert AzureSettings().azure_search_endpoint != "https://from-another-directory.search.windows.net"
    assert RetrievalEnv().document_parsers != "from-another-directory"
