"""Start-up check of the configured storage, parsing and search backends (specs/015 AC6, AC9, AC14).

A cloud deployment must not quietly write uploads to a pod's disk or search an empty local index because a
setting is missing, so a selected Azure backend without its SDK or settings stops the process at start-up with a
message naming the fix. Each process checks the backends it uses: the API all of them, ``mcp-offers`` the blob
store and the parsers, ``mcp-profile-kb`` the search, the ingest script the parsers and the search.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from retrieval.azure.common import AzureSdkMissingError, auth_mode, has_key, require_sdk
from retrieval.azure.settings import AzureSettings, get_azure_settings

Backend = Literal["blob_store", "parsers", "search"]
ALL_BACKENDS: tuple[Backend, ...] = ("blob_store", "parsers", "search")


class BackendConfigError(RuntimeError):
    """A selected backend lacks its SDK or a setting; the message names the fix."""


def validate_backends(
    needs: Iterable[Backend],
    *,
    blob_store: str = "local",
    azure: AzureSettings | None = None,
) -> dict[str, str]:
    """``{backend: "local" | "azure (key)" | "azure (entra)" ...}`` for the start-up log (never a secret).

    Raises :class:`BackendConfigError` when a selected backend cannot work."""
    wanted = set(needs)
    modes: dict[str, str] = {}
    try:
        if "blob_store" in wanted:
            modes["blob_store"] = _blob_store(blob_store, azure)
    except AzureSdkMissingError as exc:
        raise BackendConfigError(str(exc)) from exc
    return modes


def _blob_store(kind: str, azure: AzureSettings | None) -> str:
    if kind == "local":
        return "local"
    if kind != "azure":
        raise BackendConfigError(f"BLOB_STORE={kind!r}: use local or azure")
    require_sdk("BLOB_STORE=azure", "azure.storage.blob.aio")
    s = azure or get_azure_settings()
    if not s.azure_storage_container:
        raise BackendConfigError("BLOB_STORE=azure needs AZURE_STORAGE_CONTAINER (docs/azure.md)")
    if has_key(s.azure_storage_connection_string):
        return "azure (key)"
    if not s.azure_storage_account_url:
        raise BackendConfigError(
            "BLOB_STORE=azure needs AZURE_STORAGE_ACCOUNT_URL (Microsoft Entra ID) or "
            "AZURE_STORAGE_CONNECTION_STRING (key) (docs/azure.md)"
        )
    return f"azure ({auth_mode(None)})"
