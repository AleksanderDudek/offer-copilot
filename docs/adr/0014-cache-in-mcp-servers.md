---
status: accepted
date: 2026-12-08
---

# 0014 — Server-side caching in MCP servers, keys include the index version

## Context and problem statement
Spec §10.1 asks for Redis caching of `search`/`graph_search` and `fetch_offer`.

## Decision drivers
- correct invalidation
- no stale results after a rebuild
- works without Redis

## Considered options
1. Client-side cache in the gateway
2. Cache inside the MCP servers

## Decision outcome
Chosen: **cache inside the servers**. `agentkit.cache` offers Redis/memory/null backends. `mcp-profile-kb` keys results by tool + arguments + index version (changes on every ingest/graph build), `mcp-offers` caches fetched pages for an hour by URL.

### Consequences
- Bad / trade-off: Each server owns its cache policy; the gateway stays simple.
- Cached profile text is personal data: a deleted document must leave the cache, not wait for the TTL. profile-kb
  clears older entries when the version moves (on a call, and every 5 s by a watcher) and drops a result whose
  version moved while it was computed. Process-memory caches are bounded by size, not only by entry count.

## Links
- docs/spec.md §10.1 · `agentkit/cache.py`
- specs/009-latency-streaming-cache-parallel-matching · `db/migrations/006_index_version.sql`, `007_index_version_before.sql` · `mcp_servers/profile_kb/service.py`
