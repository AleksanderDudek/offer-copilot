---
status: accepted
date: 2026-12-08
---

# 0004 — Provenance is enforced by the database

## Context and problem statement
Every fact shown to the user or used by the writer must be traceable to the profile text it came from. A convention is easy to break in a refactor.

## Decision drivers
- no ungrounded edges
- graceful evidence for derived relations

## Considered options
1. Convention + tests
2. `CHECK (cardinality(evidence_chunk_ids) > 0)` on entities and relations

## Decision outcome
Chosen: **database constraint**. Inserts without evidence fail. Derived relations (taxonomy, similarity) carry the evidence of the two grounded entities they connect and an `origin` label.

### Consequences
- Bad / trade-off: Derived edges need care to pick evidence; done once in `kg/resolve.py`.

## Links
- `db/migrations/002_knowledge_graph.sql` · DECISIONS 5
