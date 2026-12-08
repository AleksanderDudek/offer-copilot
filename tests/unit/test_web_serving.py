"""specs/011 AC10: the built web UI is served at `/` by the API (one origin); without a build, the bundled UI."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from app.api.routes import STATIC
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


def _hash(script: str) -> str:
    import base64
    import hashlib

    return "'sha256-" + base64.b64encode(hashlib.sha256(script.encode()).digest()).decode() + "'"


async def test_pages_carry_a_csp_that_allows_only_their_own_inline_scripts(tmp_path: Path) -> None:
    """Security review of spec 011: an injected script cannot run, and nothing can be sent to another origin."""
    out = _export(tmp_path)
    page = (
        '<html><script src="/_next/static/a.js"></script><script>self.__next_f.push([1,"x"])</script></html>'
    )
    (out / "index.html").write_text(page)
    settings = Settings(_env_file=None, web_dir=out)  # type: ignore[call-arg]
    async with _client(settings) as c:
        for path in ("/", "/history/", "/no-such-page/"):
            csp = (await c.get(path)).headers["content-security-policy"]
            assert "default-src 'self'" in csp and "connect-src 'self'" in csp, path
            assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp and "base-uri 'none'" in csp
            assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0], path
        home = (await c.get("/")).headers["content-security-policy"]
        assert _hash('self.__next_f.push([1,"x"])') in home
        assert (await c.get("/_next/static/app-abc123.js")).headers["content-security-policy"] == (
            "frame-ancestors 'none'"  # assets keep the API-wide header
        )


async def test_a_miss_under_an_api_path_is_the_api_json_404(settings: Settings) -> None:
    async with _client(settings) as c:
        r = await c.get("/runs/abc/no-such-thing")
        assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
        assert "web not found" in (await c.get("/no-such-page/")).text


async def test_a_build_made_after_start_up_is_not_half_served(tmp_path: Path) -> None:
    """The mount is decided once: `/` must not switch to an export whose assets are not mounted."""
    web_dir = tmp_path / "later"
    settings = Settings(_env_file=None, web_dir=web_dir)  # type: ignore[call-arg]
    async with _client(settings) as c:
        _export(tmp_path).rename(web_dir)
        home = await c.get("/")
        assert "/static/app.js" in home.text  # still the bundled UI until a restart


def test_api_prefixes_match_the_dev_proxy() -> None:
    import re

    from app.api.web import API_PREFIXES
    from app.config import ROOT

    config = (ROOT / "web" / "next.config.ts").read_text()
    block = config.split("API_PREFIXES = [", 1)[1].split("]", 1)[0]
    assert set(re.findall(r'"([^"]+)"', block)) == set(API_PREFIXES)


def test_the_bundled_ui_says_a_model_wrote_the_draft() -> None:
    """specs/013 AC6 in the UI served when the web export is not built: the same note, the models set as text."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'role="note" aria-label="About this draft"' in html
    assert "Drafted by a model" in html and "check every line before you send it" in html
    assert (
        '$("#aiNoteModels").textContent = ' in js and "aiNote(null)" in js
    )  # the live draft names no models
    assert not re.search(r"aiNote\w*\"\)\.innerHTML", js)
