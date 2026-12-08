---
status: accepted
date: 2026-12-08
---

# 0012 — Quick check = triage interrupt after matching, in the same run

## Context and problem statement
Users screen many offers and apply to few. Writing and reviewing are the most expensive steps.

## Decision drivers
- no repeated analysis when the user decides to apply
- one run history
- resume after restarts

## Considered options
1. Separate 'quick' and 'full' runs
2. Interrupt after matching in quick mode; resume with draft/stop

## Decision outcome
Chosen: **triage interrupt**. `mode: quick` adds an `awaiting_triage` pause after `profile_matcher`; `resume {action: draft}` continues to the writer with all state kept, `stop` ends the run (status `stopped`, the name migration 004 already uses).

### Consequences
- Bad / trade-off: One more interrupt type for clients to handle.

## Links
- docs/spec.md §9.4 · `app/graph/nodes/triage.py`
