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
- `agentkit/cache.py`: `Cache` protocol (`get`, `set(ttl)`, `clear(prefix)`), `MemoryCache` (LRU, 2048 entries,
  TTL), `RedisCache` (JSON values, `oc:cache:` key prefix, fails open: one warning, then behaves as a miss),
  `NullCache`; `make_cache(backend, url)` and `cache_key(*parts)` (SHA-256 of canonical JSON). `CACHE_BACKEND` =
  `auto` (Redis when `REDIS_URL` is set, else memory) | `redis` | `memory` | `none`.
- Index version: migration `006_index_version.sql` — `kb_state(version bigint)` and a statement-level trigger on
  `documents`, `chunks`, `kg_entities`, `kg_relations`, `kg_communities`, `skill_taxonomy` that bumps it. Every
  write path is covered without code changes, inside the writer's transaction.
- profile-kb: `search`, `graph_search`, `global_search` go through `ProfileKB._cached(tool, args, compute)`: read the
  version **before** computing (data is never older than its key), key `profile_kb:<version>:<hash>`, TTL
  `PROFILE_CACHE_TTL_S` (3600). When a server sees a version different from the last one it saw, it clears its
  `profile_kb:` entries (a deleted document's text does not linger in Redis until the TTL).
- Query embeddings: `CachedQueryEmbedder` wraps the embedder in profile-kb (in-process LRU, 1024 entries, keyed by
  model id + text); documents are not cached.
- offers: `fetch_offer` results cached under `offers:fetch:<hash(url, allowed domains, max bytes)>` for
  `OFFER_CACHE_TTL_S`; errors are not cached. One shared `httpx.AsyncClient` per server process (keep-alive); the
  SSRF checks run per request and per redirect as before.
- Tool logs carry `cache: hit|miss`.

## Risks
- Batches see only their own evidence: a requirement whose best evidence was retrieved for another requirement
  can score lower. Mitigation: default batch size covers typical offers in one batch; the golden set guards it.
- Cached search results hold profile text in Redis: Redis is on the internal compose network without persistence,
  entries expire within an hour and are dropped on the next index change.
- The version row is updated inside every writing transaction, so two concurrent writers to the profile tables
  (an API re-index and a script, say) queue on it until the first commits. Re-indexing is single-flight in the API;
  a non-transactional sequence would avoid the wait but could publish a version before its data, which is worse.
