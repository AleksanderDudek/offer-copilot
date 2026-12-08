"""The server the Playwright tests run against (specs/011): the real app with the web export at `/`, on its own
database, MCP servers over stdio and every model task on the scripted fake provider. For tests only.

    cd web && pnpm build                      # the export it serves
    uv run python scripts/e2e_server.py [--port 8765]

The database in `E2E_DATABASE_URL` (default: `copilot_e2e` on the compose Postgres) is dropped and created again at
each start, so its name must contain `e2e`. It gets the example profile and a graph from the rules extractor. The
fake models answer every offer the same way (`tests.graph_fakes.Script`): the tests check the flow, not the content.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from pathlib import Path

import psycopg
import uvicorn
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from agentkit.llm.config import load_models_config, set_models_config
from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel, register_fake
from app.config import ROOT
from app.db import apply_migrations, create_pool
from app.main import Overrides, create_app
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.api_harness import api_settings, mcp_env
from tests.graph_fakes import Script

DEFAULT_URL = "postgresql://copilot:copilot@localhost:5433/copilot_e2e"
WEB_DIR = ROOT / "web" / "out"


def recreate_database(url: str) -> None:
    name = str(conninfo_to_dict(url).get("dbname", ""))
    if "e2e" not in name:
        sys.exit(
            f"E2E_DATABASE_URL must name a database with 'e2e' in it (it is dropped at start), not {name!r}"
        )
    with psycopg.connect(make_conninfo(url, dbname="postgres"), autocommit=True, connect_timeout=5) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


async def seed(url: str) -> None:
    await apply_migrations(url)
    pool = await create_pool(url, max_size=2)
    try:
        embedder = HashEmbedder(256)
        await ingest_profile(pool, ROOT / "data" / "profile.example", embedder)
        await build_graph(pool, embedder, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    finally:
        await pool.close()


def fake_models() -> None:
    """Every task on fake models (the unit-test config); the primary one answers from the scripted responder."""
    for key in list(os.environ):
        if key.startswith("MODEL__") or key == "MODEL_PROFILE":
            del os.environ[key]
    set_models_config(load_models_config(ROOT / "tests" / "fixtures" / "models.test.yaml"))
    register_fake("primary", FakeChatModel()).responder = Script()
    register_fake("backup", FakeChatModel())


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not (WEB_DIR / "index.html").exists():
        sys.exit(f"{WEB_DIR} has no build: run `pnpm build` in web/ first")

    url = os.environ.get("E2E_DATABASE_URL", DEFAULT_URL)
    os.environ["EMBEDDINGS_MODEL"] = "hash:256"  # this process and the MCP servers embed the same way
    recreate_database(url)
    fake_models()
    await seed(url)

    with tempfile.TemporaryDirectory(prefix="oc-e2e-") as tmp:
        settings = api_settings(url, Path(tmp), web_dir=WEB_DIR, api_keys=None)
        app = create_app(settings, Overrides(mcp_env=mcp_env(settings)))
        config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
        print(f"e2e server on http://127.0.0.1:{args.port}", flush=True)
        await uvicorn.Server(config).serve()


if __name__ == "__main__":
    asyncio.run(main())
