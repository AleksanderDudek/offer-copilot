"""What every Azure adapter shares: the SDK check and the credential rule.

The credential rule (ADR 0019): a key when its setting is set, otherwise Microsoft Entra ID through
``DefaultAzureCredential`` (workload identity on AKS, a managed identity on a VM, ``az login`` on a laptop; set
``AZURE_TOKEN_CREDENTIALS=prod`` in a deployment to leave out the developer credentials). Async clients need the
async credential, sync clients the sync one.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Literal

from pydantic import SecretStr

if TYPE_CHECKING:
    from azure.core.credentials import AzureKeyCredential, TokenCredential
    from azure.core.credentials_async import AsyncTokenCredential

SDK_HINT = "install the Azure extra: `uv sync --extra azure` (image: `docker build --build-arg EXTRAS=azure`)"
AuthMode = Literal["key", "entra"]


def describe(exc: BaseException) -> str:
    """``<ErrorType> (HTTP <status>)`` for logs and messages: enough to act on, nothing from the response body
    (which can echo a blob name, a document's text or a request id)."""
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__} (HTTP {status})" if status else type(exc).__name__


class AzureSdkMissingError(RuntimeError):
    """The ``azure`` extra is not installed."""


def require_sdk(feature: str, module: str = "azure.identity") -> None:
    """Import ``module`` (and azure-identity) or raise :class:`AzureSdkMissingError` naming the extra."""
    for name in dict.fromkeys(("azure.identity", module)):
        try:
            importlib.import_module(name)
        except ImportError as exc:
            raise AzureSdkMissingError(f"{feature} needs the Azure SDKs: {SDK_HINT}") from exc


def has_key(key: SecretStr | None) -> bool:
    return key is not None and bool(key.get_secret_value().strip())


def auth_mode(key: SecretStr | None) -> AuthMode:
    return "key" if has_key(key) else "entra"


def key_credential(key: SecretStr) -> AzureKeyCredential:
    from azure.core.credentials import AzureKeyCredential

    return AzureKeyCredential(key.get_secret_value().strip())


def entra_credential() -> TokenCredential:
    """A sync ``DefaultAzureCredential`` (for the sync Document Intelligence client and token providers)."""
    require_sdk("Microsoft Entra ID authentication")
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential()


def entra_credential_async() -> AsyncTokenCredential:
    """An async ``DefaultAzureCredential`` (for the aio Blob and Search clients); close it with the client."""
    require_sdk("Microsoft Entra ID authentication")
    from azure.identity.aio import DefaultAzureCredential

    return DefaultAzureCredential()


def credential_for(key: SecretStr | None) -> AzureKeyCredential | TokenCredential:
    """Sync clients: the key credential when a key is set, else Entra ID."""
    return key_credential(key) if key is not None and has_key(key) else entra_credential()


def credential_for_async(key: SecretStr | None) -> AzureKeyCredential | AsyncTokenCredential:
    """Async clients: the key credential when a key is set, else Entra ID (async)."""
    return key_credential(key) if key is not None and has_key(key) else entra_credential_async()
