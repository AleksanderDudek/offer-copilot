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

## Stage 2 — provider-agnostic model layer
- `config/models.yaml`: providers (Anthropic, OpenAI, Google, OpenRouter via OpenAI protocol, Ollama, fake),
  catalog with capabilities and current Claude 5.5 prices (incl. cache read/write), nine tasks, embeddings,
  profiles `cheap` / `quality` / `local` (`all_tasks` overlay, no cloud fallbacks offline).
- `app/llm/config.py`: Pydantic-validated config; layering tasks → profile → `MODEL__<TASK>` → request
  overrides; override syntax `provider:model|fallback:model`; glob catalog entries (`ollama:*`).
- `app/llm/capabilities.py`: `requires ⊆ caps` for model *and* fallbacks, unknown models/providers/tasks are
  errors, missing keys are warnings.
- `app/llm/registry.py`: the only place clients are built (`init_chat_model`; OpenRouter through the OpenAI
  client + `base_url`); `get_model`, `get_runnable` (`.with_fallbacks`), instance cache.
- `app/llm/structured.py`: `get_structured` (native structured output or JSON mode, one repair round),
  `get_text`, `get_tool_caller`; explicit fallback over 429/5xx/timeouts/refusals/missing keys/bad output;
  every paid attempt becomes a `UsageRecord`.
- `app/llm/provider_features.py`: Anthropic `json_schema` structured output (Claude 5.5 rejects forced
  tool choice), prompt-caching markers for long system prompts, capability-gated `temperature`/`effort`.
- `app/llm/usage.py`: cost incl. cache tokens, per-run USD budget, `llm_called` events, JSON logs.
- `GET /models`: effective task → model mapping (what is actually sent) + validation issues.
- 30+ unit tests on fake models (no keys); verified live against a local Ollama model.

## Stage 3 — mcp-offers
- `mcp_servers/offers`: FastMCP server with `fetch_offer(url)` and `parse_offer(html, url?)`.
- Fetching is defensive: http(s) only, no credentials in URLs, domain allowlist (`OFFERS_ALLOWED_DOMAINS`,
  subdomains included) re-checked on every redirect hop, hosts resolving to private/loopback/link-local
  addresses refused (SSRF), body streamed and capped at 2 MB, 15 s timeout, content-type check.
- Parsing: JSON-LD `JobPosting` (incl. `@graph`) → title, company, location, salary, employment type, skills,
  description; otherwise cleaned main text (selectolax/lexbor) without nav/header/footer/scripts; 40k-char cap.
- `mcp_servers/common.py`: shared CLI (`--transport stdio|http --host --port`) and JSON call logging.
- Tests with mocked HTTP (respx): allowlist, redirects, SSRF, size limits, timeout, content type, parsing.
  Verified against live justjoin.it pages (they carry JSON-LD).
