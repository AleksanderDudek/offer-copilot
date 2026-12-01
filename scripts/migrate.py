"""Apply pending SQL migrations: `uv run python scripts/migrate.py`."""

import asyncio

from app.config import get_settings
from app.db import apply_migrations


async def main() -> None:
    applied = await apply_migrations(get_settings().database_url)
    print("applied:", ", ".join(applied) if applied else "nothing (up to date)")


if __name__ == "__main__":
    asyncio.run(main())
