"""Request body limits, enforced before authentication and before FastAPI buffers or parses a body.

FastAPI reads and parses a body (JSON or a multipart form) before any dependency runs, the auth guard included, so
an unauthenticated client could otherwise make the server hold an arbitrarily large body. This ASGI middleware:

- refuses a declared ``Content-Length`` above the limit at once (413);
- counts the bytes actually received and stops the request when they pass the limit (413) — this also covers
  chunked bodies and servers that let ``Transfer-Encoding`` win over ``Content-Length``;
- on the upload paths requires a plain ``Content-Length`` body (411 otherwise), so the size is known up front.

Uploads get ``UPLOAD_MAX_BYTES`` plus room for the multipart framing; everything else 1 MB (the largest JSON body,
a run with 60k characters of offer text or an edited draft, is far below that). The route caps the file again.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MULTIPART_OVERHEAD = 64 * 1024  # boundaries and part headers around the file
DEFAULT_MAX_BYTES = 1_000_000
NO_BODY = frozenset({"GET", "HEAD", "OPTIONS"})


class BodyLimit:
    def __init__(
        self,
        app: ASGIApp,
        *,
        upload_paths: Iterable[str],
        upload_max_bytes: int,
        default_max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        self.app = app
        self.upload_paths = frozenset(upload_paths)
        self.upload_max_bytes = upload_max_bytes
        self.default_max_bytes = default_max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in NO_BODY:
            await self.app(scope, receive, send)
            return
        upload = scope["path"] in self.upload_paths
        limit = self.upload_max_bytes + MULTIPART_OVERHEAD if upload else self.default_max_bytes
        shown = self.upload_max_bytes if upload else self.default_max_bytes
        too_large = f"the request is larger than the {shown / 1_000_000:g} MB limit"
        headers = dict(scope["headers"])
        length = headers.get(b"content-length")
        chunked = b"transfer-encoding" in headers
        if upload and (chunked or length is None):
            await _reject(
                send, 411, "send the file with a Content-Length header (chunked uploads are not accepted)"
            )
            return
        if length is not None:
            if not length.isdigit():
                await _reject(send, 400, "invalid Content-Length")
                return
            if int(length) > limit:
                await _reject(send, 413, too_large)
                return

        received = 0

        async def counted() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:  # FastAPI re-raises HTTPException from body parsing: the client gets 413
                    raise HTTPException(413, too_large)
            return message

        await self.app(scope, counted, send)


async def _reject(send: Send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),  # the unread body must not be parsed as the next request
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
