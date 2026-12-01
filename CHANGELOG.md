# Changelog

Stages follow `docs/spec.md` §12. Decisions that go beyond the spec are in `docs/DECISIONS.md`.

## Stage 0 — skeleton
- uv project (Python 3.12), pinned dependencies (`pyproject.toml` ranges + exact `uv.lock`).
- Directory layout from spec §9, `app/config.py` (pydantic-settings), `CLAUDE.md`, `.env.example`.
- ruff (lint + format), mypy strict for `app/`, `kg/`, `mcp_servers/`, pytest with asyncio.
- `docker compose up postgres` → PostgreSQL 16 + pgvector on `127.0.0.1:5433`.
