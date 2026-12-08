# 009 — latency: live draft, cache, parallel matching: design

## Live draft (`draft_delta`)
- `agentkit.llm.TextTask.ainvoke(messages, on_delta=None)`. With `on_delta`, each candidate is called with
  `model.astream(...)`; chunks are summed into one `AIMessageChunk` (that sum is what usage, refusal and truncation
  checks read, exactly as for `ainvoke`). Without `on_delta` nothing changes (evals and scripts keep `ainvoke`).
- `agentkit.llm.streaming.DeltaBuffer(on_delta, restore, attempt)`: text is released only up to the last whitespace
  (pseudonymisation placeholders never contain whitespace, so a placeholder is always restored whole), restored by
  the active redactor, and coalesced (at most one callback per 100 ms, everything flushed at the end).
  `on_delta(text, attempt)`; `attempt` is the candidate's fallback index, so a client drops text of an earlier
  attempt when a higher one starts.
- Token counts: the openai-protocol providers send usage in a stream only when asked (`stream_usage=True`, set in
  `provider_features.chat_model_kwargs`); Anthropic, Gemini and Ollama send it by default. If a streamed message
  still has no `usage_metadata`, `TokenCounts.estimate(input_messages, output_text)` (4 characters ≈ 1 token)
  is recorded with `UsageRecord.estimated = True` — the budget is charged, never silently zero.
- Writer: `on_delta = lambda text, attempt: emit("draft_delta", {"revision": r, "attempt": attempt, "text": text})`
  only when an emitter is bound (`agentkit.tracing.events.has_emitter()`), i.e. under the API's run manager.
  The UI shows the raw stream (`<cv>` / `<message>` tags are parsed client-side with the same rules as
  `parse_draft`).
- `RunManager.emit`: types in `EPHEMERAL_EVENTS = {"draft_delta"}` get no `seq`, go only to live subscribers, are not
  appended to the in-memory replay buffer and not persisted. `events()` yields them without moving its
  `seen` cursor; the SSE route writes them without an `id:` line, so `Last-Event-ID` stays on the last stored
  event.

## Per-provider concurrency
- `ProviderConfig.max_concurrency: int | None` (≥ 1). `agentkit/llm/concurrency.py`:
  `provider_slot(provider)` — an `asyncio.Semaphore` per (event loop, provider), created lazily.
- `_run_candidates` acquires the slot before starting the timer and the timeout; the slot is held for the whole
  attempt (a structured repair call included). `TaskAgent` (Pydantic AI) uses the same slot per candidate.
- Defaults in `config/models.yaml`: `ollama: 2`, hosted providers 8, `fake` unlimited.

## Parallel matching (ADR 0013)
- `Settings.matching_batch_size` (`MATCHING_BATCH_SIZE`, default 12, `0` = never split) → `GraphContext`. Typical
  offers (7–13 requirements, the golden set) stay one call; long ones (14+) are split.
- Retrieval and the research loop stay as they are (one pass over all requirements). Assessment: requirements
  are split into consecutive batches of at most `batch_size` (the last batch is not left with a single item: it
  merges into the previous one). Each batch gets the offer header, its own requirements block and the evidence
  of its own requirements (`EvidenceRegistry.render(only=…)` + the research hits), budgeted per batch.
- Batches run with `asyncio.gather`; each is an ordinary `get_structured("matching", …)` call (fallback, usage,
  provider slot). `build_report` runs per batch; the merged report keeps offer order, takes the overall score
  from all requirements, joins batch summaries, and takes up to five strengths / gaps round-robin across batches
  without duplicates. One batch → today's single call, unchanged prompt.

## Cache (ADR 0014)
- `agentkit/cache.py`: `Cache` protocol (`get`, `set(ttl)`, `clear(prefix) -> bool`), `MemoryCache` (LRU, 2048
  entries and 32 M characters, TTL, expired entries swept on every write), `RedisCache` (damaged values are misses) (JSON values, `oc:cache:` key prefix, fails open: one warning, then behaves as a miss),
  `NullCache`; `make_cache(backend, url)` and `cache_key(*parts)` (SHA-256 of canonical JSON). `CACHE_BACKEND` =
  `auto` (Redis when `REDIS_URL` is set, else memory) | `redis` | `memory` | `none`.
- Index version: migration `006_index_version.sql` — `kb_state(version bigint)` and a statement-level trigger on
  `documents`, `chunks`, `kg_entities`, `kg_relations`, `kg_communities`, `skill_taxonomy` that bumps it. Every
  write path is covered without code changes, inside the writer's transaction. Migration 007 runs the trigger
  BEFORE each statement: a writer takes the `kb_state` lock before any row lock (no lock-order deadlock between two
  writers).
- profile-kb: `search`, `graph_search`, `global_search` go through `ProfileKB._cached(tool, args, compute)`: read the
  version **before** computing (data is never older than its key), key `profile_kb:<version>:<hash>`, TTL
  `PROFILE_CACHE_TTL_S` (3600). When a server sees a newer version than the last one it saw (or on its first call,
  or when `kb_state` has no row — then nothing is cached), it clears its `profile_kb:` entries; the version counts as
  seen only once the clear succeeded. A watcher does the same every 5 s without a tool call, and a result whose
  version moved while it was computed is dropped right after it is written: a deleted document's text leaves the
  cache within seconds, not at the TTL.
- Query embeddings: `CachedQueryEmbedder` wraps the embedder in profile-kb (in-process LRU, 1024 entries, keyed by
  model id + text); documents are not cached.
- offers: `fetch_offer` results cached under `offers:fetch:<hash(url without fragment, fetch policy)>` for
  `OFFER_CACHE_TTL_S`; errors and pages over 256 KB are not cached. One shared `httpx.AsyncClient` per server
  process (keep-alive, cookies refused: a job board cannot link the offers a candidate opens); the SSRF checks run
  per request and per redirect as before.
- Tool logs carry `cache: hit|miss`.

## Risks
- Batches see only their own evidence (plus everything research surfaced) and may cite only that: a requirement
  whose best evidence was retrieved for another requirement can score lower. Mitigation: the default batch size
  covers typical offers in one batch; evals honour `MATCHING_BATCH_SIZE`, so the golden set can be run with a small
  size to compare. When one batch fails, the others are cancelled (TaskGroup).
- Cached search results hold profile text. In compose the MCP servers have no `REDIS_URL`, so their caches live in
  process memory; in local stdio mode they read `.env` and use Redis when `REDIS_URL` is set. If profile text goes
  to Redis, use an instance (or ACL user limited to `oc:cache:*`) with a password and no persistence, separate from
  the rate-limit counters (`allkeys-lru` eviction of large cache entries would reset the limits).
- The live draft is restored, but not yet reviewed: for writers on unredacted providers (`skip_providers`: Ollama,
  vLLM, Azure) an offer's contact details copied into the draft are visible while streaming, until the reviewer's
  contact check blocks the draft. Only the person who submitted the offer sees the stream.
- `stream_usage` is sent to every openai-protocol provider: an OpenAI-compatible server that rejects
  `stream_options` answers 400 to streamed calls (the writer under the API). Remove the provider's streaming by
  pointing the writing task at another model, or report the server.
- The CLI (`scripts/run_offer.py`) binds an emitter and therefore streams too; its deltas are not printed.
- The version row is updated inside every writing transaction, so two concurrent writers to the profile tables
  (an API re-index and a script, say) queue on it until the first commits. Re-indexing is single-flight in the API;
  a non-transactional sequence would avoid the wait but could publish a version before its data, which is worse.
