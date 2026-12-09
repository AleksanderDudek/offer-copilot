"""Start-up check of the configured storage, parsing and search backends (specs/015 AC6, AC9, AC14).

A cloud deployment must not quietly write uploads to a pod's disk or search an empty local index because a
setting is missing, so a selected Azure backend without its SDK or settings stops the process at start-up with a
message naming the fix. Each process checks the backends it uses: the API all of them, ``mcp-offers`` the blob
store and the parsers, ``mcp-profile-kb`` the search, the ingest script the parsers and the search.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from pydantic import ValidationError

from retrieval.azure.common import AzureSdkMissingError, auth_mode, has_key, require_sdk
from retrieval.azure.settings import AzureSettings, get_azure_settings
from retrieval.config import RetrievalConfig, get_retrieval_config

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
        if "parsers" in wanted:
            modes["parsers"] = _parsers(azure)
        if "search" in wanted:
            modes["search"] = _search(azure)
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


def _retrieval_config() -> RetrievalConfig:
    try:
        return get_retrieval_config()
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise BackendConfigError(
            f"config/retrieval.yaml or its environment override ({where}): {first['msg']}"
        ) from exc


def _parsers(azure: AzureSettings | None) -> str:
    prefer = _retrieval_config().parsers.prefer
    names = ",".join(prefer)
    if "azure_document_intelligence" not in prefer:
        return names
    require_sdk("DOCUMENT_PARSERS=azure_document_intelligence", "azure.ai.documentintelligence")
    s = azure or get_azure_settings()
    endpoint = s.azure_document_intelligence_endpoint
    if not endpoint:
        raise BackendConfigError(
            "parsers.prefer names azure_document_intelligence: set AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT (docs/azure.md)"
        )
    key = s.azure_document_intelligence_key
    if not has_key(key) and ".api.cognitive.microsoft.com" in endpoint:
        raise BackendConfigError(
            "Microsoft Entra ID needs the Document Intelligence resource's custom-subdomain endpoint "
            "(https://<name>.cognitiveservices.azure.com/), not the regional one; or set "
            "AZURE_DOCUMENT_INTELLIGENCE_KEY (docs/azure.md)"
        )
    return f"{names} ({auth_mode(key)})"


def _search(azure: AzureSettings | None) -> str:
    cfg = _retrieval_config()
    if cfg.backend == "pg":
        return "pg"
    require_sdk("RETRIEVAL_BACKEND=azure_ai_search", "azure.search.documents.aio")
    s = azure or get_azure_settings()
    if not s.azure_search_endpoint:
        raise BackendConfigError(
            "retrieval.backend azure_ai_search needs AZURE_SEARCH_ENDPOINT (docs/azure.md)"
        )
    return f"azure_ai_search, index {cfg.azure_ai_search.index} ({auth_mode(s.azure_search_api_key)})"
