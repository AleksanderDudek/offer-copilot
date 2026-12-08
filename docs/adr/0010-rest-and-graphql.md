---
status: accepted
date: 2026-12-08
---

# 0010 — REST for the UI and simple clients, GraphQL for integrations

## Context and problem statement
Spec §9.2 asks for GraphQL next to REST over the same services.

## Decision drivers
- no duplicated business logic
- the UI keeps simple, cacheable REST + SSE
- integrations can fetch nested run data in one request

## Considered options
1. REST only
2. GraphQL only
3. both over `app/services/`

## Decision outcome
Chosen: **both over shared services**. REST (+SSE) is the primary interface for the UI and scripts; GraphQL (Strawberry, `/graphql`) serves nested reads (run → match → evidence), mutations and a `runEvents` subscription. Contract tests assert both return the same data for the same run. Depth limits and DataLoaders guard the GraphQL side.

### Consequences
- Bad / trade-off: Two schemas to document; mitigated by generating both from the same Pydantic models where possible.

## Links
- docs/spec.md §9 · `app/services/`, `app/graphql/`
- specs/010-graphql · `tests/integration/test_graphql.py` (contract REST ≡ GraphQL, DataLoader batching, subscriptions)
