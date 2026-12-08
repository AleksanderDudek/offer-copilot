"""Blob storage for uploaded files (offers, profile documents). Local directory by default; Azure Blob plugs in
behind :class:`BlobStore` (v3 stage 16). URIs are opaque to callers: ``local://<key>``.

Keys are generated here (content hash + sanitised name), never taken from the client, so a filename cannot
escape the storage root.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from pathlib import Path, PurePath
from typing import Protocol

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class BlobNotFoundError(LookupError):
    pass


class BlobStore(Protocol):
    scheme: str

    async def put(self, data: bytes, filename: str) -> str: ...

    async def get(self, uri: str) -> bytes: ...

    async def delete(self, uri: str) -> bool: ...


def blob_key(data: bytes, filename: str) -> str:
    """``<sha256[:32]>/<safe name>``: identical uploads share a key (deduplication), names stay readable."""
    name = _SAFE.sub("_", PurePath(filename).name).strip("._") or "file"
    return f"{hashlib.sha256(data).hexdigest()[:32]}/{name[:120]}"


class LocalBlobStore:
    scheme = "local"

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _path(self, uri: str) -> Path:
        prefix = f"{self.scheme}://"
        if not uri.startswith(prefix):
            raise BlobNotFoundError(f"not a {self.scheme} blob: {uri!r}")
        path = (self.root / uri[len(prefix) :]).resolve()
        if not path.is_relative_to(self.root):
            raise BlobNotFoundError(f"outside the blob store: {uri!r}")
        return path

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
        path = self._path(uri)
        if not path.is_file():
            return False
        await asyncio.to_thread(path.unlink)
        with contextlib.suppress(OSError):  # drop the hash folder when it is empty
            path.parent.rmdir()
        return True
