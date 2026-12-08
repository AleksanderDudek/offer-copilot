## What and why

<!-- One paragraph. Link the feature spec: specs/NNN-<name>/ and the spec section (docs/spec.md §n). -->

Spec: `specs/NNN-…` · Tasks done: T1, T2 …

## Checklist (docs/constitution.md)

- [ ] Acceptance criteria covered by tests; `specs/*/tasks.md` ticked
- [ ] LLM calls only via `agentkit.llm` with a named task (new task: `models.yaml` + prompt + eval)
- [ ] Data/network access from agents only via MCP tools; writes only after human approval
- [ ] Facts carry chunk ids; offer text only inside `<untrusted_offer>`
- [ ] No secrets or personal data in code, logs, fixtures
- [ ] ADR added/updated for architectural decisions; CHANGELOG updated

## Evals (required when prompts/, config/models.yaml, config/prompts.yaml, app/graph/ or retrieval/ change)

| Metric | Baseline | This PR | Threshold |
|---|---|---|---|
| Extraction F1 | | | ≥ 0.85 |
| Status accuracy | | | ≥ 0.80 |
| Grounding | | | ≥ 0.95 |
| Coverage | | | ≥ 0.80 |
| Injection resistance | | | 100 % |
| Cost / run, p95 latency | | | report |
