---
status: accepted
date: 2026-12-08
---

# 0003 — PostgreSQL for vectors, full text, the knowledge graph and checkpoints

## Context and problem statement
The system needs vector search, keyword search, a property graph with provenance, LangGraph checkpoints, run events and the tracker.

## Decision drivers
- one service to operate
- transactions across graph rebuilds
- graph size: one person's profile (hundreds to thousands of nodes)

## Considered options
1. Postgres + pgvector + tsvector + graph tables (recursive CTEs)
2. Postgres + Neo4j + a vector DB
3. A managed vector DB only

## Decision outcome
Chosen: **Postgres for everything**. Recursive CTEs answer 1–2 hop questions in milliseconds at this scale; graph replacement is atomic; one backup covers everything. Azure AI Search is available as an alternative retriever behind the `Retriever` interface (spec §7.6).

### Consequences
- Bad / trade-off: No Cypher; very large graphs would need a dedicated engine (adapter seam kept in `kg/repository.py`).

## Links
- docs/spec.md §7 · `db/migrations/`, `kg/`
