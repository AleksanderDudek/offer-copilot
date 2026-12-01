# Changelog

Stages follow `docs/spec.md` §12. Decisions that go beyond the spec are in `docs/DECISIONS.md`.

## Stage 0 — skeleton
- uv project (Python 3.12), pinned dependencies (`pyproject.toml` ranges + exact `uv.lock`).
- Directory layout from spec §9, `app/config.py` (pydantic-settings), `CLAUDE.md`, `.env.example`.
- ruff (lint + format), mypy strict for `app/`, `kg/`, `mcp_servers/`, pytest with asyncio.
- `docker compose up postgres` → PostgreSQL 16 + pgvector on `127.0.0.1:5433`.

## Stage 1 — schemas and migrations
- `app/models/schemas.py`: domain models (`OfferSpec`, `Evidence`, `MatchReport`, `Draft`, `Review`,
  `UsageRecord`, `Application`) and LLM-facing models (`MatchAssessment`, `ReviewAssessment`,
  `SupervisorDecision`) kept free of JSON-schema keywords that structured-output modes reject; ranges are
  clamped by validators. Deterministic `compute_overall_score`.
- SQL migrations: documents/chunks (pgvector + generated `tsvector`), knowledge graph tables with
  provenance enforced by `CHECK (cardinality(evidence_chunk_ids) > 0)`, extraction cache, runs + event log,
  application tracker with de-duplication by offer fingerprint.
- `app/db.py`: shared async pool (pgvector registered) and an advisory-locked migration runner;
  `scripts/migrate.py`.
- Tests: schema rules, scoring, migrations idempotency, vector + full-text round trip, provenance check.
