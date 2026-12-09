# 009 — latency: live draft, cache, parallel matching: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §7 (`draft_delta`), §9.2 (UI "draft pisany na żywo"), §10.1
·  **Owner:** maintainer (accepted autonomously, see specs/001)

## Problem
The writer is the slowest node (tens of seconds) and the candidate stares at a spinner until the whole draft
exists. Every run repeats the same profile searches (the same skills come up offer after offer) and re-embeds the
same queries; the same offer URL is fetched again on a retry. Long offers (20+ requirements) are assessed in one
large structured call, so matching time grows with the offer, and nothing bounds how many calls go to one
provider at once (a local Ollama serves one or two requests at a time).

## User stories
- As a candidate, I want to watch the draft being written, so I can start reading (or stop a bad run) early.
- As a candidate, I want repeated checks of similar offers to be faster and not slower after I update my profile.
- As an operator, I want long offers matched in parallel without overloading a provider, and to set the limit per
  provider.

## Acceptance criteria
- **AC1** — Given a run followed over SSE, when the writer runs, then `draft_delta` events arrive while the model is
  still writing (`{node: "writer", revision, attempt, text}`; concatenating `text` of one `revision`/`attempt`
  gives the model's output) and the finished draft still arrives in `node_finished`. `draft_delta` events carry no
  `seq`/`id`, are not stored in `run_events` and are not replayed to a stream that connects later.
- **AC2** — Given personal data is pseudonymised for the writer's provider, then no `draft_delta` text contains a
  placeholder (`[EMAIL_1]` …): text is restored before it is sent, and a placeholder split across chunks is never
  sent half-restored.
- **AC3** — Given the writer's first model fails mid-stream and a fallback model answers, then the deltas of the
  fallback carry `attempt` + 1 (the client discards the earlier attempt) and usage is recorded exactly as for a
  non-streamed call (the fallback's tokens, the failed model in `errors`). Given a streamed response carries no token counts, then the counts are
  estimated from the text, the usage record says `estimated: true`, and the run budget is still charged.
- **AC4** — Given an offer with more requirements than `MATCHING_BATCH_SIZE`, then requirements are assessed in
  batches that run concurrently and are merged into one `MatchReport` (every requirement once, in offer order,
  same provenance rules); with at most `MATCHING_BATCH_SIZE` requirements the node makes one assessment call as
  before.
- **AC5** — Given `max_concurrency: N` for a provider in `config/models.yaml`, then at most N calls to that
  provider are in flight at once across the process (waiting for a slot does not count against the call's
  timeout); providers without the setting are not limited.
- **AC6** — Given `search`, `graph_search` or `global_search` is called twice with the same arguments and the
  profile index unchanged, then the second answer comes from the cache and is identical. Given any write to the
  profile or graph tables (ingest, graph build, profile upload or delete) in between, then the second call is
  computed again (keys carry an index version that every such write bumps) and entries of older versions are
  dropped.
- **AC7** — Given `fetch_offer` is called again for the same URL within `OFFER_CACHE_TTL_S` (default 3600) under the
  same fetch policy, then the page is not fetched again; failures are not cached.
- **AC8** — Given `REDIS_URL` is unset, then caching works in process memory (bounded); given Redis is unreachable,
  then tools still answer (no caching) and a warning is logged once; `CACHE_BACKEND=none` turns caching off.
- **AC9** — Given the same query text is embedded twice by one profile-kb process, then the embedding model runs
  once (in-process LRU of query embeddings).

## Out of scope
- UI rendering of `draft_delta` (stage P9, Next.js).
- Streaming of structured outputs (they are emitted as events when ready, as today).
- Caching LLM answers (non-deterministic, prompt-dependent; prompt caching on the provider side already applies).
