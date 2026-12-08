"""specs/012 AC6: the load server is the real API behind a key, with the rate limiter out of the way, no web build,
and fake models that take a set time, are capped like a cloud provider and keep a bounded call log."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.config import ModelsConfig, get_models_config
from agentkit.llm.fake import FakeChatModel, get_fake
from scripts.e2e_server import CLOUD_CONCURRENCY, LOAD_CALL_LOG, LOAD_LIMIT, fake_models, load_settings
from tests.api_harness import serve

KEY = "k" * 32


async def test_the_load_server_settings(
    tmp_path: Path,
    clean_db: AsyncConnectionPool[Any],
    migrated_url: str,
    fake_config: ModelsConfig,  # restores the process-wide model config afterwards
    fakes: dict[str, FakeChatModel],
) -> None:
    fake_models(0.5, max_calls=LOAD_CALL_LOG, max_concurrency=CLOUD_CONCURRENCY)
    assert get_models_config().providers["fake"].max_concurrency == CLOUD_CONCURRENCY == 8
    for name in ("primary", "backup"):
        assert get_fake(name).latency_s == 0.5 and get_fake(name).max_calls == LOAD_CALL_LOG

    settings = load_settings(migrated_url, tmp_path, KEY)
    assert settings.rate_limit_reads_per_minute == settings.rate_limit_writes_per_minute == LOAD_LIMIT
    assert not (settings.web_dir / "index.html").exists()

    # any client, not only a local one: k6 runs in a container
    async with serve(settings, client=("172.17.0.2", 50000)) as client:
        assert (await client.get("/runs")).status_code == 401
        ok = await client.get("/runs", headers={"Authorization": f"Bearer {KEY}"})
        assert ok.status_code == 200
        page = await client.get("/", headers={"X-API-Key": KEY})
        assert page.status_code == 200 and "text/html" in page.headers["content-type"]  # the bundled page
        assert client.app.state.web is None  # type: ignore[attr-defined]
        for _ in range(40):  # far above the default write limit of 30 a minute
            r = await client.post(
                "/runs/estimate", json={}, headers={"X-API-Key": KEY}, timeout=httpx.Timeout(10)
            )
            assert r.status_code == 200
