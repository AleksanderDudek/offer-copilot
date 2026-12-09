"""Ingest the candidate profile: `uv run python scripts/ingest.py [--reembed] [--profile-dir DIR]`."""

import argparse
import asyncio
import json
from pathlib import Path

from agentkit.llm.embeddings import get_embedder
from agentkit.tracing import setup_logging
from app.config import get_settings
from app.db import apply_migrations, create_pool
from retrieval.backends import BackendConfigError, validate_backends
from retrieval.ingest import ingest_profile


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reembed", action="store_true", help="re-embed every chunk (after a model change)")
    parser.add_argument("--profile-dir", type=Path, default=None)
    args = parser.parse_args()
    settings = get_settings()
    setup_logging(settings.log_level, as_json=False)
    try:
        validate_backends(("parsers", "search"))
    except BackendConfigError as exc:
        raise SystemExit(str(exc)) from exc
    await apply_migrations(settings.database_url)
    pool = await create_pool(settings.database_url, max_size=2)
    try:
        report = await ingest_profile(
            pool, args.profile_dir or settings.effective_profile_dir, get_embedder(), reembed=args.reembed
        )
    finally:
        await pool.close()
    print(json.dumps(report.as_dict(), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
