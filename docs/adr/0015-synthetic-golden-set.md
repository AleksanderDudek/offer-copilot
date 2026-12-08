---
status: accepted
date: 2026-12-08
---

# 0015 — Golden set: synthetic offers in the style of real ones

## Context and problem statement
Spec §11 names nine real job offers. Their text is third-party content, they expire, and the expected results depend on the real candidate profile, which is not in the repository.

## Decision drivers
- reproducible evals in CI
- no copied job ads in a public repo
- real offers still usable privately

## Considered options
1. Commit the real ads
2. Synthetic offers covering the same requirement themes + a git-ignored private folder

## Decision outcome
Chosen: **synthetic + private**. `evals/golden/*.yaml` are written in the style of the named offers (fictional companies) with expected results against the demo profile; `evals/golden/private/` (git-ignored) takes real offers in the same format.

### Consequences
- Bad / trade-off: Synthetic text may be cleaner than real ads; the private set covers real-world noise.

## Links
- docs/spec.md §11 · `evals/golden/`
