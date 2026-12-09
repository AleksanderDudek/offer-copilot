"""Uploaded offers in an Azure Blob Storage container (``BLOB_STORE=azure``, specs/015 AC5-AC6).

URIs are ``azblob://<key>`` with the same content-addressed key as the local store; the container comes from the
settings, so a stored URI cannot name another account or container. Authentication follows the credential rule
of :mod:`retrieval.azure.common`: a connection string when set, otherwise Microsoft Entra ID (the identity needs
"Storage Blob Data Contributor" on the container, docs/azure.md).

Errors: a missing blob is :class:`BlobNotFoundError` (``get``) or ``False`` (``delete``); any other service failure
is :class:`BlobUnavailableError` carrying the error type and HTTP status only (a service message can quote the
blob URL, and the blob name is the uploaded file's name).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from retrieval.azure.common import entra_credential_async, has_key, require_sdk
from retrieval.blobs import (
    BlobNotFoundError,
    BlobUnavailableError,
    blob_key,
    blob_key_from_uri,
    is_foreign,
)

if TYPE_CHECKING:
    from azure.core.credentials_async import AsyncTokenCredential
    from retrieval.azure.settings import AzureSettings

log = logging.getLogger(__name__)


def describe(exc: BaseException) -> str:
    """``<ErrorType> (HTTP <status>)``: enough to act on, nothing from the response body."""
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__} (HTTP {status})" if status else type(exc).__name__


class AzureBlobStore:
    scheme = "azblob"

    def __init__(self, container: Any, credential: AsyncTokenCredential | None = None) -> None:
        """``container``: an ``azure.storage.blob.aio.ContainerClient`` (or a fake with the same calls)."""
        self._container = container
        self._credential = credential

    @classmethod
    def from_settings(cls, s: AzureSettings) -> AzureBlobStore:
        require_sdk("BLOB_STORE=azure", "azure.storage.blob.aio")
        from azure.storage.blob.aio import ContainerClient

        if not s.azure_storage_container:
            raise ValueError("AZURE_STORAGE_CONTAINER is not set")
        timeout = int(s.azure_timeout_s)  # the transport's connection and read timeouts, in seconds
        conn = s.azure_storage_connection_string
        if conn is not None and has_key(conn):
            client = ContainerClient.from_connection_string(
                conn.get_secret_value(),
                container_name=s.azure_storage_container,
                connection_timeout=timeout,
                read_timeout=timeout,
            )
            return cls(client)
        if not s.azure_storage_account_url:
            raise ValueError("AZURE_STORAGE_ACCOUNT_URL is not set")
        credential = entra_credential_async()
        client = ContainerClient(
            s.azure_storage_account_url,
            s.azure_storage_container,
            credential=credential,
            connection_timeout=timeout,
            read_timeout=timeout,
        )
        return cls(client, credential)

    async def put(self, data: bytes, filename: str) -> str:
        from azure.storage.blob import ContentSettings

        key = blob_key(data, filename)
        try:
            await self._container.upload_blob(
                key,
                data,
                overwrite=True,  # content-addressed: the same key always holds the same bytes
                content_settings=ContentSettings(content_type="application/octet-stream"),
            )
        except Exception as exc:
            raise BlobUnavailableError(f"Blob Storage refused the upload: {describe(exc)}") from exc
        return f"{self.scheme}://{key}"

    async def get(self, uri: str) -> bytes:
        from azure.core.exceptions import ResourceNotFoundError

        key = blob_key_from_uri(uri, self.scheme)
        try:
            downloader = await self._container.download_blob(key)
            data: bytes = await downloader.readall()
        except ResourceNotFoundError as exc:
            raise BlobNotFoundError("the blob is not in the container") from exc
        except Exception as exc:
            raise BlobUnavailableError(f"Blob Storage did not return the file: {describe(exc)}") from exc
        return data

    async def delete(self, uri: str) -> bool:
        from azure.core.exceptions import ResourceNotFoundError

        if is_foreign(uri, self.scheme):
            log.warning("blob of another store left in place", extra={"scheme": uri.partition("://")[0]})
            return False
        key = blob_key_from_uri(uri, self.scheme)
        try:
            await self._container.delete_blob(key)
        except ResourceNotFoundError:
            return False
        except Exception as exc:
            raise BlobUnavailableError(f"Blob Storage did not delete the file: {describe(exc)}") from exc
        return True

    async def aclose(self) -> None:
        await self._container.close()
        if self._credential is not None:
            await self._credential.close()
