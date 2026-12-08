"""The server the Playwright tests (specs/011) and the load tests (specs/012) run against: the real app on its own
database, MCP servers over stdio and every model task on the scripted fake provider. For tests only.

    cd web && pnpm build                      # the export it serves
    uv run python scripts/e2e_server.py [--port 8765]

    export LOAD_API_KEY=$(openssl rand -hex 24)
    uv run python scripts/e2e_server.py --load [--latency 2] [--port 8766]   # then loadtest/run.sh

`--load` needs no web build; it requires the API key named by `--api-key-env`, raises the rate limits out of the
way, makes the fake models answer after `--latency` seconds and caps the fake provider at the same
`max_concurrency` (8) as the cloud providers, so model calls queue the way they would in production.

The database in `E2E_DATABASE_URL` (default: `copilot_e2e` on the compose Postgres) is dropped and created again at
each start, so its name must end in `_e2e` and, unless `--force`, it must be on this machine. It gets the example
profile and a graph from the rules extractor. The fake models answer every offer the same way
(`tests.graph_fakes.Script`): the tests check the flow, not the content. Provider keys, tracing, Redis and libpq
host settings are dropped from the environment first, and the settings `.env` could bring back are pinned to local
values, so nothing a developer has set leaves the machine. Admin endpoints are off under `--load` (it may listen beyond this
machine; the tests' admin token is in the repository).
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import psycopg
import uvicorn
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from agentkit.llm.config import load_models_config, set_models_config
from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel, register_fake
from app.config import ROOT, Settings
from app.db import apply_migrations, create_pool
from app.main import Overrides, create_app
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.api_harness import api_settings, mcp_env
from tests.graph_fakes import Script

DEFAULT_URL = "postgresql://copilot:copilot@localhost:5433/copilot_e2e"
LOAD_URL = "postgresql://copilot:copilot@localhost:5433/copilot_load_e2e"
LOAD_LIMIT = 1_000_000  # requests per minute: high enough that the limiter is never what a load test measures
CLOUD_CONCURRENCY = 8  # max_concurrency of the cloud providers in config/models.yaml
LOAD_CALL_LOG = 1_000  # newest fake-model calls kept in memory during a load test
WEB_DIR = ROOT / "web" / "out"
LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
# Settings a developer may have exported that would send data out or change what runs: provider keys and
# endpoints, tracing, the shared Redis, the model routing (fake_models() replaces it), and the libpq variables that
# would send a connection to another server than the URL names.
OUTBOUND = re.compile(
    r"(_API_KEY|_KEY|_SECRET|_TOKEN|_ENDPOINT)$|^(LANGFUSE_|OTEL_|AZURE_|MODEL__)|^(MODEL_PROFILE|REDIS_URL)$"
    r"|^PG(HOST|HOSTADDR|SERVICE|SERVICEFILE)$"
)
# Settings the app and the MCP servers would otherwise read back from the project's .env (an exported variable wins
# over .env, even a blank one): no shared Redis, no model profile.
PINNED = {"REDIS_URL": "", "CACHE_BACKEND": "memory", "MODEL_PROFILE": ""}
# libpq parameters that pick the server apart from the host the URL shows
REDIRECTS = ("hostaddr", "service")


def check_database(url: str, *, force: bool = False) -> str:
    """The name of the throw-away database, or exit: it is dropped at every start."""
    params = conninfo_to_dict(url)
    name, host = str(params.get("dbname", "")), str(params.get("host", ""))
    if not name.endswith("_e2e"):
        sys.exit(
            f"E2E_DATABASE_URL must name a database ending in '_e2e' (it is dropped at start), not {name!r}"
        )
    if force:
        return name
    if host not in LOCAL_HOSTS:
        sys.exit(
            f"E2E_DATABASE_URL points at {host!r}, not this machine: pass --force if that is really meant"
        )
    if redirect := [key for key in REDIRECTS if params.get(key)]:
        sys.exit(f"E2E_DATABASE_URL sets {', '.join(redirect)}: pass --force if that is really meant")
    return name


def connected_locally(host: str, hostaddr: str) -> bool:
    """Whether libpq actually reached this machine: a Unix socket or a loopback address."""
    if host.startswith("/"):
        return True
    try:
        return ipaddress.ip_address(hostaddr).is_loopback
    except ValueError:
        return False


def clean_environment() -> list[str]:
    """Drop the variables `OUTBOUND` matches (also from what the MCP servers inherit) and pin `PINNED`; returns the
    names dropped."""
    dropped = sorted(key for key in os.environ if OUTBOUND.search(key))
    for key in dropped:
        del os.environ[key]
    os.environ.update(PINNED)
    return dropped


def recreate_database(url: str, *, force: bool = False) -> None:
    name = check_database(url, force=force)
    with psycopg.connect(make_conninfo(url, dbname="postgres"), autocommit=True, connect_timeout=5) as conn:
        if not force and not connected_locally(conn.info.host, conn.info.hostaddr):
            sys.exit(f"E2E_DATABASE_URL reached {conn.info.host!r}, not this machine: pass --force if meant")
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


def fake_models(
    latency_s: float = 0.0, max_calls: int | None = None, max_concurrency: int | None = None
) -> None:
    """Every task on fake models (the unit-test config); the primary one answers from the scripted responder."""
    cfg = load_models_config(ROOT / "tests" / "fixtures" / "models.test.yaml")
    if max_concurrency is not None:
        fake = cfg.providers["fake"].model_copy(update={"max_concurrency": max_concurrency})
        cfg = cfg.model_copy(update={"providers": {**cfg.providers, "fake": fake}})
    set_models_config(cfg)
    options: dict[str, Any] = {"latency_s": latency_s, "max_calls": max_calls}
    register_fake("primary", FakeChatModel(**options)).responder = Script(max_seen=max_calls)
    register_fake("backup", FakeChatModel(**options))


def load_settings(url: str, tmp: Path, api_key: str) -> Settings:
    """The API for a load test: key required, no web build, rate limits out of the way, admin endpoints off."""
    return api_settings(
        url,
        tmp,
        web_dir=tmp / "no-web-build",
        api_keys=api_key,
        admin_token=None,
        rate_limit_reads_per_minute=LOAD_LIMIT,
        rate_limit_writes_per_minute=LOAD_LIMIT,
    )


async def serve(url: str, port: int, host: str = "127.0.0.1", api_key: str | None = None) -> None:
    await seed(url)
    with tempfile.TemporaryDirectory(prefix="oc-e2e-") as tmp:
        if api_key:
            settings = load_settings(url, Path(tmp), api_key)
        else:
            settings = api_settings(url, Path(tmp), web_dir=WEB_DIR, api_keys=None)
        app = create_app(settings, Overrides(mcp_env=mcp_env(settings)))
        config = uvicorn.Config(app, host=host, port=port, log_level="warning")
        print(f"{'load' if api_key else 'e2e'} server on http://{host}:{port}", flush=True)
        await uvicorn.Server(config).serve()


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--port", type=int, default=None, help="default 8765, with --load 8766")
    parser.add_argument("--force", action="store_true", help="allow a database on another host")
    parser.add_argument("--load", action="store_true", help="serve for the k6 load tests (loadtest/)")
    parser.add_argument("--latency", type=float, default=2.0, help="--load: seconds each model call takes")
    parser.add_argument("--api-key-env", default="LOAD_API_KEY", help="--load: variable holding the API key")
    parser.add_argument("--host", default="127.0.0.1", help="--load: address to listen on")
    parser.add_argument(
        "--max-concurrency",
        type=int,
        default=CLOUD_CONCURRENCY,
        help="--load: model calls in flight at once (default: the cloud providers' cap; raise it to find the "
        "API's own limit)",
    )
    args = parser.parse_args()
    if not args.load and not (WEB_DIR / "index.html").exists():
        sys.exit(f"{WEB_DIR} has no build: run `pnpm build` in web/ first")
    api_key = os.environ.get(args.api_key_env, "") if args.load else None
    if args.load and len(api_key or "") < 16:
        sys.exit(
            f"--load needs an API key of 16+ characters in {args.api_key_env} (e.g. `openssl rand -hex 24`)"
        )

    url = os.environ.get("E2E_DATABASE_URL", LOAD_URL if args.load else DEFAULT_URL)
    dropped = clean_environment()
    if dropped:
        print(f"e2e server: ignoring {', '.join(dropped)}", flush=True)  # names only, never values
    os.environ["EMBEDDINGS_MODEL"] = "hash:256"  # this process and the MCP servers embed the same way
    recreate_database(url, force=args.force)  # blocking I/O, before the event loop starts
    if args.load:
        fake_models(args.latency, max_calls=LOAD_CALL_LOG, max_concurrency=args.max_concurrency)
    else:
        fake_models()
    port = args.port or (8766 if args.load else 8765)
    asyncio.run(serve(url, port, args.host if args.load else "127.0.0.1", api_key))


if __name__ == "__main__":
    main()
