"""Build the real FastAPI app for integration tests: tmp upload and profile folders, fake LLM, MCP over stdio
(or a fake gateway), and an httpx client that looks like a local caller (127.0.0.1, Host ``localhost``)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from app.config import Settings
from app.main import Overrides, create_app

ADMIN_TOKEN = "admin-token-for-tests-0123"
ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def api_settings(db_url: str, tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": db_url,
        "apply_migrations": False,
        "log_json": False,
        "log_level": "WARNING",
        "embeddings_model": "hash:256",
        "admin_token": ADMIN_TOKEN,
        "uploads_dir": tmp_path / "uploads",
        "profile_dir": tmp_path / "profile",
        "profile_rebuild_extractor": "rules",
        "retention_sweep_hours": 0,
        **overrides,
    }
    return Settings(_env_file=None, **values)


def mcp_env(settings: Settings) -> dict[str, str]:
    """Environment of the stdio MCP servers: same database and upload folder as the API."""
    return {
        "DATABASE_URL": settings.database_url,
        "EMBEDDINGS_MODEL": "hash:256",
        "APPLY_MIGRATIONS": "false",
        "LOG_LEVEL": "WARNING",
        "UPLOADS_DIR": str(settings.uploads_dir),
        "PROFILE_DIR": str(settings.profile_dir),
    }


@asynccontextmanager
async def serve(
    settings: Settings,
    overrides: Overrides | None = None,
    *,
    client: tuple[str, int] = ("127.0.0.1", 50000),
    base_url: str = "http://localhost",
) -> AsyncIterator[httpx.AsyncClient]:
    overrides = overrides or Overrides()
    if overrides.tools is None and overrides.mcp_env is None:
        overrides.mcp_env = mcp_env(settings)
    app = create_app(settings, overrides)
    transport = httpx.ASGITransport(app=app, client=client)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=base_url, timeout=60) as c,
    ):
        c.app = app  # type: ignore[attr-defined]
        yield c


async def wait_for(check: Callable[[], Any], timeout_s: float = 30.0) -> Any:
    """Poll an async ``check`` until it returns something truthy (e.g. a re-index that has finished)."""
    for _ in range(int(timeout_s / 0.05)):
        result = await check()
        if result:
            return result
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in text.split("\n\n"):
        etype = next((ln[7:] for ln in block.splitlines() if ln.startswith("event: ")), None)
        data = next((ln[6:] for ln in block.splitlines() if ln.startswith("data: ")), None)
        if etype and data:
            out.append((etype, json.loads(data)))
    return out
