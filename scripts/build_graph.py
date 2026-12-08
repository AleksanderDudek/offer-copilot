"""Build the knowledge graph from ingested chunks.

    uv run python scripts/build_graph.py [--extractor auto|llm|rules] [--force] [--profile cheap]

`auto` (default) uses the LLM extractor (task `kg_extraction`) and falls back to the deterministic rules
extractor when no model is reachable (no key, no credit, offline). `--force` re-extracts every chunk.
"""

import argparse
import asyncio
import json

from agentkit.llm.embeddings import get_embedder
from agentkit.tracing import setup_logging
from app.config import get_settings
from app.db import apply_migrations, create_pool
from kg.build import build_graph


async def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--extractor", choices=["auto", "llm", "rules"], default="auto")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--profile", default=None, help="model profile from config/models.yaml")
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()
    settings = get_settings()
    setup_logging(settings.log_level, as_json=False)
    await apply_migrations(settings.database_url)
    pool = await create_pool(settings.database_url, max_size=args.concurrency + 1)
    try:
        report = await build_graph(
            pool,
            get_embedder(),
            settings.taxonomy_path,
            extractor=args.extractor,
            force=args.force,
            concurrency=args.concurrency,
            profile=args.profile,
        )
    finally:
        await pool.close()
    print(json.dumps(report.as_dict(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
