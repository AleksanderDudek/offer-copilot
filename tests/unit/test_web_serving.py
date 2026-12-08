"""specs/011 AC10: the built web UI is served at `/` by the API (one origin); without a build, the bundled UI."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app


def _export(root: Path) -> Path:
    """A miniature `next build` export (`trailingSlash`: every page is <page>/index.html)."""
    out = root / "out"
    (out / "history").mkdir(parents=True)
    (out / "_next" / "static").mkdir(parents=True)
    (out / "index.html").write_text("<html>web home</html>")
    (out / "history" / "index.html").write_text("<html>web history</html>")
    (out / "404.html").write_text("<html>web not found</html>")
    (out / "_next" / "static" / "app-abc123.js").write_text("console.log(1)")
    return out


def _client(settings: Settings) -> httpx.AsyncClient:
    app = create_app(settings)  # no lifespan: nothing here needs the database
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, web_dir=_export(tmp_path))  # type: ignore[call-arg]


async def test_the_export_is_served_and_api_routes_win(settings: Settings) -> None:
    async with _client(settings) as c:
        home = await c.get("/")
        assert home.status_code == 200 and "web home" in home.text
        assert home.headers["content-type"].startswith("text/html")
        assert "web history" in (await c.get("/history/")).text
        moved = await c.get("/history")
        assert moved.status_code in (307, 308) and moved.headers["location"].endswith("/history/")
        asset = await c.get("/_next/static/app-abc123.js")
        assert asset.status_code == 200 and asset.text == "console.log(1)"
        assert (await c.get("/healthz")).json() == {"status": "ok"}  # an API route, not a file
        assert (await c.get("/static/app.js")).status_code == 200  # the bundled UI's files stay reachable
        missing = await c.get("/no-such-page/")
        assert missing.status_code == 404 and "web not found" in missing.text
        assert home.headers["x-frame-options"] == "DENY"


async def test_no_build_serves_the_bundled_ui(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, web_dir=tmp_path / "nothing")  # type: ignore[call-arg]
    async with _client(settings) as c:
        home = await c.get("/")
        assert home.status_code == 200 and "/static/app.js" in home.text
        assert (await c.get("/history/")).status_code == 404


async def test_the_export_path_cannot_escape(settings: Settings) -> None:
    """StaticFiles refuses paths outside WEB_DIR (no `..` traversal)."""
    async with _client(settings) as c:
        assert (await c.get("/..%2F..%2Fpyproject.toml")).status_code == 404
        assert (await c.get("/history/../../pyproject.toml")).status_code == 404
