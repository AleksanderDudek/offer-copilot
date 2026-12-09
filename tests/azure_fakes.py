"""In-memory stand-ins for the Azure SDK clients the adapters use (specs/015). They implement only the calls the
adapters make, raise the SDK's own exceptions, and record what they were asked, so a test can check the request as
well as the result. ``fail_with`` makes the next calls raise, to test the adapters' failure paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from azure.core.exceptions import HttpResponseError, ResourceNotFoundError


def http_error(
    status: int, message: str = "service says: secret-detail /container/blob-name.pdf"
) -> HttpResponseError:
    """An ``HttpResponseError`` with a status and a message the adapters must not pass on."""
    err = HttpResponseError(message=message)
    err.status_code = status
    return err


@dataclass
class _Downloader:
    data: bytes

    async def readall(self) -> bytes:
        return self.data


@dataclass
class FakeContainerClient:
    """``azure.storage.blob.aio.ContainerClient``: ``upload_blob``, ``download_blob``, ``delete_blob``, ``close``."""

    name: str = "uploads"
    blobs: dict[str, bytes] = field(default_factory=dict)
    calls: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    fail_with: Exception | None = None
    closed: bool = False

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    async def upload_blob(self, name: str, data: bytes, **kwargs: Any) -> None:
        self.calls.append(("upload_blob", name, kwargs))
        self._maybe_fail()
        if name in self.blobs and not kwargs.get("overwrite"):
            raise HttpResponseError(message="BlobAlreadyExists")
        self.blobs[name] = bytes(data)

    async def download_blob(self, name: str, **kwargs: Any) -> _Downloader:
        self.calls.append(("download_blob", name, kwargs))
        self._maybe_fail()
        if name not in self.blobs:
            raise ResourceNotFoundError(message="The specified blob does not exist.")
        return _Downloader(self.blobs[name])

    async def delete_blob(self, name: str, **kwargs: Any) -> None:
        self.calls.append(("delete_blob", name, kwargs))
        self._maybe_fail()
        if name not in self.blobs:
            raise ResourceNotFoundError(message="The specified blob does not exist.")
        del self.blobs[name]

    async def close(self) -> None:
        self.closed = True
