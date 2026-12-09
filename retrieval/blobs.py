"""Blob storage for uploaded offers. A local directory (``local://<key>``) by default, an Azure Blob Storage
container (``azblob://<key>``, :mod:`retrieval.azure.blobs`) with ``BLOB_STORE=azure``. URIs are opaque to callers.

Keys are generated here (content hash + sanitised name), never taken from the client, so a filename cannot
escape the storage root, and a URI names no account or container: a stored URI cannot point elsewhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from retrieval.azure.settings import AzureSettings

log = logging.getLogger(__name__)

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class BlobNotFoundError(LookupError):
    pass


class BlobUnavailableError(RuntimeError):
    """The storage service failed (timeout, throttling, outage); retrying later may work. The message holds no
    service response text and no blob name."""


class BlobStore(Protocol):
    scheme: str

    async def put(self, data: bytes, filename: str) -> str: ...

    async def get(self, uri: str) -> bytes: ...

    async def delete(self, uri: str) -> bool: ...

    async def aclose(self) -> None: ...


def blob_key(data: bytes, filename: str) -> str:
    """``<sha256[:32]>/<safe name>``: identical uploads share a key (deduplication), names stay readable."""
    name = _SAFE.sub("_", PurePath(filename).name).strip("._") or "file"
    return f"{hashlib.sha256(data).hexdigest()[:32]}/{name[:120]}"


def blob_key_from_uri(uri: str, scheme: str) -> str:
    """The key of a ``<scheme>://<key>`` URI. :class:`BlobNotFoundError` for another scheme, an empty key, a leading
    ``/``, a backslash or a ``..`` path segment (``CV..final.pdf`` is a name, not a segment)."""
    prefix = f"{scheme}://"
    if not uri.startswith(prefix):
        raise BlobNotFoundError(f"not a {scheme} blob")
    key = uri[len(prefix) :]
    if (
        not key
        or key.startswith("/")
        or "\\" in key
        or any(part in ("", ".", "..") for part in key.split("/"))
    ):
        raise BlobNotFoundError(f"not a valid {scheme} blob key")
    return key


def is_foreign(uri: str, scheme: str) -> bool:
    """A URI of another store (e.g. ``local://`` rows after a switch to ``BLOB_STORE=azure``)."""
    return not uri.startswith(f"{scheme}://")


def make_blob_store(kind: str, local_root: Path, azure: AzureSettings | None = None) -> BlobStore:
    """The store ``BLOB_STORE`` selects; :func:`retrieval.backends.validate_backends` checked it at start-up."""
    if kind == "azure":
        from retrieval.azure.blobs import AzureBlobStore
        from retrieval.azure.settings import get_azure_settings

        return AzureBlobStore.from_settings(azure or get_azure_settings())
    return LocalBlobStore(local_root)


class LocalBlobStore:
    scheme = "local"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _path(self, uri: str) -> Path:
        path = (self.root / blob_key_from_uri(uri, self.scheme)).resolve()
        if not path.is_relative_to(self.root):
            raise BlobNotFoundError("outside the blob store")
        return path

    async def aclose(self) -> None:
        return None

    async def put(self, data: bytes, filename: str) -> str:
        key = blob_key(data, filename)
        path = self.root / key

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(data)
            tmp.replace(path)  # atomic: readers never see a half-written file

        await asyncio.to_thread(write)
        return f"{self.scheme}://{key}"

    async def get(self, uri: str) -> bytes:
        path = self._path(uri)
        if not path.is_file():
            raise BlobNotFoundError(uri)
        return await asyncio.to_thread(path.read_bytes)

    async def delete(self, uri: str) -> bool:
        if is_foreign(uri, self.scheme):
            log.warning("blob of another store left in place", extra={"scheme": uri.partition("://")[0]})
            return False
        path = self._path(uri)
        if not path.is_file():
            return False
        await asyncio.to_thread(path.unlink)
        with contextlib.suppress(OSError):  # drop the hash folder when it is empty
            path.parent.rmdir()
        return True
