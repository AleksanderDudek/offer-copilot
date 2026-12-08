---
status: accepted
date: 2026-12-08
---

# 0013 — Matching assessment in parallel batches inside the node

## Context and problem statement
Long offers (20+ requirements) make one structured assessment call slow. Spec §10.1 asks for fan-out/fan-in with per-provider concurrency limits.

## Decision drivers
- latency
- bounded concurrency per provider
- simple tests and checkpoints

## Considered options
1. LangGraph `Send` per requirement batch
2. asyncio fan-out inside the node with a per-provider semaphore

## Decision outcome
Chosen: **asyncio fan-out in the node**. Requirements are split into batches (`MATCHING_BATCH_SIZE`); batches run concurrently under `agentkit.llm.concurrency` limits and merge into one report; a single batch keeps today's one-call path.

### Consequences
- Bad / trade-off: Evidence is repeated across batches (more input tokens); batch size trades cost for latency.

## Links
- docs/spec.md §10.1 · `app/graph/nodes/profile_matcher.py`
- specs/009-latency-streaming-cache-parallel-matching · `agentkit/llm/concurrency.py` · `MATCHING_BATCH_SIZE` (default 12)
