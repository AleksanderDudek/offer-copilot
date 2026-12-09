"""Shared fixtures. Integration fixtures create a throw-away database per test session."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.config import ModelsConfig, load_models_config, set_models_config
from agentkit.llm.fake import FakeChatModel, clear_fakes, register_fake
from app.db import apply_migrations, create_pool

DEFAULT_ADMIN_URL = "postgresql://copilot:copilot@localhost:5433/postgres"


def _admin_url() -> str:
    return os.environ.get("TEST_DATABASE_URL", DEFAULT_ADMIN_URL)


def _with_db(url: str, dbname: str) -> str:
    base, _, _ = url.rpartition("/")
    return f"{base}/{dbname}"


@pytest.fixture(scope="session")
def pg_url() -> Any:
    admin = _admin_url()
    try:
        with psycopg.connect(admin, autocommit=True, connect_timeout=3) as conn:
            name = f"oc_test_{uuid.uuid4().hex[:8]}"
            conn.execute(f'CREATE DATABASE "{name}"')
    except psycopg.OperationalError as exc:  # pragma: no cover - depends on environment
        pytest.skip(
            f"PostgreSQL not available ({exc.__class__.__name__}); run `docker compose up -d postgres`"
        )
    url = _with_db(admin, name)
    yield url
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
async def migrated_url(pg_url: str) -> str:
    await apply_migrations(pg_url)
    return pg_url


@pytest.fixture(scope="session")
async def pool(migrated_url: str) -> AsyncIterator[AsyncConnectionPool[Any]]:
    p = await create_pool(migrated_url, max_size=5)
    yield p
    await p.close()


TABLES = (
    "audit_log, uploads, run_events, runs, applications, kg_resolution_cache, kg_communities, kg_relations, kg_entities, "
    "kg_extractions, skill_taxonomy, chunks, documents, legacy_ats_statuses, legacy_ats_imports"
)


@pytest.fixture
async def clean_db(pool: AsyncConnectionPool[Any]) -> AsyncConnectionPool[Any]:
    async with pool.connection() as conn:
        await conn.execute(f"TRUNCATE {TABLES} CASCADE")
    return pool


FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture
def fake_config(monkeypatch: pytest.MonkeyPatch) -> Iterator[ModelsConfig]:
    """Process-wide model config pointing every task at fake models; restored after the test."""
    for key in list(__import__("os").environ):
        if key.startswith("MODEL__") or key == "MODEL_PROFILE":
            monkeypatch.delenv(key, raising=False)
    cfg = load_models_config(FIXTURES / "models.test.yaml")
    set_models_config(cfg)
    yield cfg
    set_models_config(None)
    clear_fakes()


@pytest.fixture
def fakes(fake_config: ModelsConfig) -> dict[str, FakeChatModel]:
    return {
        "primary": register_fake("primary", FakeChatModel()),
        "backup": register_fake("backup", FakeChatModel()),
        "json-only": register_fake("json-only", FakeChatModel()),
    }


@pytest.fixture(autouse=True)
def _fresh_parsed_uploads() -> Iterator[None]:
    """mcp-offers reuses parsed uploads within a process: no test sees another's."""
    from mcp_servers.offers.service import clear_parsed_uploads

    clear_parsed_uploads()
    yield
    clear_parsed_uploads()
