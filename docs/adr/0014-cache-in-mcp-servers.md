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

## Links
- docs/spec.md §10.1 · `agentkit/cache.py`
