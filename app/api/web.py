"""Serving the built web UI (``web/out``, specs/011, ADR 0009) at ``/``.

- Every page gets a Content-Security-Policy that allows the app's own files and exactly the inline scripts that
  page shipped with (sha256 of each, computed once per file): an injected script does not run, and
  ``connect-src 'self'`` keeps the API key in this origin even if one did.
- Under an API path a miss is the API's JSON 404, not the UI's 404 page (clients parse it).
"""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import anyio
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

# The API's top-level paths; web/next.config.ts proxies the same list in development (a test keeps them equal).
API_PREFIXES = (
    "admin",
    "applications",
    "audit",
    "graphql",
    "health",
    "healthz",
    "metrics",
    "models",
    "profile",
    "readyz",
    "runs",
    "uploads",
)

INLINE_SCRIPT = re.compile(r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)


def page_csp(html: str) -> str:
    hashes = sorted(
        {
            "'sha256-" + base64.b64encode(hashlib.sha256(body.encode()).digest()).decode() + "'"
            for body in INLINE_SCRIPT.findall(html)
            if body.strip()
        }
    )
    return "; ".join(
        [
            "default-src 'self'",
            " ".join(["script-src 'self'", *hashes]),
            "style-src 'self' 'unsafe-inline'",  # React style attributes; styles cannot send data out
            "img-src 'self' data:",
            "font-src 'self'",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


class WebFiles(StaticFiles):
    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True)
        self.root = directory
        self._csp: dict[tuple[str, float], str] = {}

    async def csp_for(self, path: Path) -> str:
        stat = await anyio.Path(path).stat()
        key = (str(path), stat.st_mtime)
        if key not in self._csp:
            self._csp[key] = page_csp(await anyio.Path(path).read_text(encoding="utf-8", errors="replace"))
        return self._csp[key]

    async def page(self, path: Path, status_code: int = 200) -> FileResponse:
        response = FileResponse(path, status_code=status_code, media_type="text/html")
        response.headers["content-security-policy"] = await self.csp_for(path)
        return response

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path.split("/", 1)[0] in API_PREFIXES:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        response = await super().get_response(path, scope)
        if isinstance(response, FileResponse) and str(response.path).endswith(".html"):
            response.headers["content-security-policy"] = await self.csp_for(Path(response.path))
        return response


def web_files(web_dir: Path) -> WebFiles | None:
    """The export to serve, decided once at start-up (a build made later needs a restart)."""
    return WebFiles(web_dir) if (web_dir / "index.html").is_file() else None
