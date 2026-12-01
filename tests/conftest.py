"""Shared fixtures. Integration fixtures create a throw-away database per test session."""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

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
    "run_events, runs, applications, kg_resolution_cache, kg_communities, kg_relations, kg_entities, "
    "kg_extractions, skill_taxonomy, chunks, documents"
)


@pytest.fixture
async def clean_db(pool: AsyncConnectionPool[Any]) -> AsyncConnectionPool[Any]:
    async with pool.connection() as conn:
        await conn.execute(f"TRUNCATE {TABLES} CASCADE")
    return pool
