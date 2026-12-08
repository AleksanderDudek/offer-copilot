"""The server the Playwright tests run against (specs/011): the real app with the web export at `/`, on its own
database, MCP servers over stdio and every model task on the scripted fake provider. For tests only.

    cd web && pnpm build                      # the export it serves
    uv run python scripts/e2e_server.py [--port 8765]

The database in `E2E_DATABASE_URL` (default: `copilot_e2e` on the compose Postgres) is dropped and created again at
each start, so its name must end in `_e2e` and, unless `--force`, it must be on this machine. It gets the example
profile and a graph from the rules extractor. The fake models answer every offer the same way
(`tests.graph_fakes.Script`): the tests check the flow, not the content. Provider keys, tracing and Redis settings
are dropped from the environment first, so nothing a developer has exported leaves the machine.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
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
LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
# Settings a developer may have exported that would send data out or change what runs: provider keys and
# endpoints, tracing, the shared Redis, the model routing (fake_models() replaces it).
OUTBOUND = re.compile(
    r"(_API_KEY|_KEY|_SECRET|_TOKEN|_ENDPOINT)$|^(LANGFUSE_|OTEL_|AZURE_|MODEL__)|^(MODEL_PROFILE|REDIS_URL)$"
)


def check_database(url: str, *, force: bool = False) -> str:
    """The name of the throw-away database, or exit: it is dropped at every start."""
    params = conninfo_to_dict(url)
    name, host = str(params.get("dbname", "")), str(params.get("host", ""))
    if not name.endswith("_e2e"):
        sys.exit(
            f"E2E_DATABASE_URL must name a database ending in '_e2e' (it is dropped at start), not {name!r}"
        )
    if host not in LOCAL_HOSTS and not force:
        sys.exit(
            f"E2E_DATABASE_URL points at {host!r}, not this machine: pass --force if that is really meant"
        )
    return name


def clean_environment() -> list[str]:
    """Drop the variables `OUTBOUND` matches (also from what the MCP servers inherit); returns their names."""
    dropped = sorted(key for key in os.environ if OUTBOUND.search(key))
    for key in dropped:
        del os.environ[key]
    return dropped


def recreate_database(url: str, *, force: bool = False) -> None:
    name = check_database(url, force=force)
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
    set_models_config(load_models_config(ROOT / "tests" / "fixtures" / "models.test.yaml"))
    register_fake("primary", FakeChatModel()).responder = Script()
    register_fake("backup", FakeChatModel())


async def serve(url: str, port: int) -> None:
    await seed(url)
    with tempfile.TemporaryDirectory(prefix="oc-e2e-") as tmp:
        settings = api_settings(url, Path(tmp), web_dir=WEB_DIR, api_keys=None)
        app = create_app(settings, Overrides(mcp_env=mcp_env(settings)))
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        print(f"e2e server on http://127.0.0.1:{port}", flush=True)
        await uvicorn.Server(config).serve()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--force", action="store_true", help="allow a database on another host")
    args = parser.parse_args()
    if not (WEB_DIR / "index.html").exists():
        sys.exit(f"{WEB_DIR} has no build: run `pnpm build` in web/ first")

    url = os.environ.get("E2E_DATABASE_URL", DEFAULT_URL)
    dropped = clean_environment()
    if dropped:
        print(f"e2e server: ignoring {', '.join(dropped)}", flush=True)  # names only, never values
    os.environ["EMBEDDINGS_MODEL"] = "hash:256"  # this process and the MCP servers embed the same way
    recreate_database(url, force=args.force)  # blocking I/O, before the event loop starts
    fake_models()
    asyncio.run(serve(url, args.port))


if __name__ == "__main__":
    main()
