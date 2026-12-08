# 009 — latency: live draft, cache, parallel matching: tasks

- [x] **T1** — `TextTask` streaming (`on_delta`, `DeltaBuffer`, `stream_usage`, estimated usage), writer
  `draft_delta`, ephemeral events in the run manager and SSE · AC1, AC2, AC3
  (tests: `tests/unit/test_streaming.py`, `tests/integration/test_api_e2e.py::test_draft_streams_live`)
- [x] **T2** — `max_concurrency` + `agentkit/llm/concurrency.py`; batched matching (`MATCHING_BATCH_SIZE`) · AC4, AC5
  (tests: `tests/unit/test_concurrency.py`, `tests/unit/test_matching_batches.py`)
- [x] **T3** — `agentkit/cache.py`, migration `006_index_version.sql`, profile-kb cache + query-embedding cache,
  offers fetch cache + shared HTTP client, settings · AC6, AC7, AC8, AC9
  (tests: `tests/unit/test_cache.py`, `tests/integration/test_mcp_cache.py`)
- [x] **T4** — `.env.example`, README, ADR 0013/0014 links, CHANGELOG, spec table, plan; golden eval (graph and
  matching changed)
- [x] **Review** — security and constitution review fixes (commit 709c94d): byte-bounded memory cache, erasure
  watcher, no cookies, TaskGroup batches, batch-scoped citations, research evidence for every batch, budget after
  the slot wait, PII counted once, migration 007 · (tests: the files above, `tests/unit/test_graph.py`)

## Verification
```bash
uv run pytest -q tests/unit/test_streaming.py tests/unit/test_concurrency.py tests/unit/test_matching_batches.py \
  tests/unit/test_cache.py tests/integration/test_mcp_cache.py tests/integration/test_api_e2e.py
uv run python evals/run_evals.py --profile local   # matching and writer changed: eval gate
```
