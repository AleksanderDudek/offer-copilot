# 013 — Security and governance docs: tasks

Starts after spec 012 is complete (stage 13 green and committed). One task at a time: test first, then code, then
tick the box and commit.

- [x] **T1** — PII scope outside a run · AC8 · `app/guardrails/pii.py::pii_scope`, used by `traced`, `kg/extract.py`,
  `kg/build.py`, `evals/common.py` · test: `tests/unit/test_guardrails.py` (each of the four tasks: placeholders in
  the fake model's prompt, originals in the result; a skipped provider gets the text as is; `traced` unchanged) ·
  evals: graph ablation and injection (kg and guardrails changed)
- [ ] **T2** — shared reference resolver · AC1 (negative cases) · `tests/unit/doc_refs.py`; `test_runbooks.py` takes
  `config` / `setting` from it · test: `tests/unit/test_doc_refs.py` (each kind resolves a good ref; fails, with a
  message, a renamed test, a nested function, a `live` test, an unconditionally skipped test, a non-test file, a
  document test, a missing file, an imported-not-defined name, a missing `Class.method`, a TS title that is not an
  `it`/`test` call or is `.skip`, an unknown table, an untracked or private `result:`, an unknown `audit:` action)
- [ ] **T3** — OWASP map + the tests it was missing · AC1 · `docs/security/owasp-llm.md`; new tests: the matcher
  never receives the raw offer, the shipped `skip_providers`, `app/graph/` imports no DB or HTTP client, the research
  loop's tool names (a test, or a residual with its risk id) · test: `tests/unit/test_governance_docs.py` (ten
  sections with exact titles, four subsections each, every ref resolves, the §12 guardrail refs present)
- [ ] **T4** — risk register · AC2 · `docs/governance/risk-register.md` (R1–R14) · test:
  `tests/unit/test_governance_docs.py` (fields, levels, mitigations with a ref, a test or a residual for each, R1–R12
  present, ids that other documents cite exist)
- [ ] **T5** — data retention + audit catalogue · AC5, AC7 · `docs/governance/data-retention.md` · test:
  `tests/unit/test_governance_docs.py` (every table listed and none unknown, a proof or "no deletion path (R<n>)" per
  row, the non-table stores, the defaults; every `AuditEntry` action catalogued with a test, no stale action, a
  computed action fails, the "Not audited" list has risk ids)
- [ ] **T6** — model card + `scripts/model_card.py` · AC3 · `cost_model.write_doc` takes marker arguments;
  `add-llm-task` skill runs `--write` · test: `tests/unit/test_model_card.py` (the table equals the committed one;
  `MODEL__*` in the environment changes nothing; every task has a "when it runs" that matches where it is called;
  pseudonymised column follows `skip_providers`; `--write` keeps the hand-written part; `--check` exits 1 on drift;
  `result:` refs resolve)
- [ ] **T7** — AI Act assessment + ADR 0017 (candidate-only scope) · AC4 · test:
  `tests/unit/test_governance_docs.py` (sections, verification date not in the future, every source a link, one on
  eur-lex)
- [ ] **T8** — AI note at the draft · AC6 · `web/src/components/AiNote.tsx`, `web/src/lib/run.ts::draftModels` · test:
  `web/src/components/AiNote.test.tsx` (models, none, an HTML-looking id escaped; `draftModels`), `web/e2e/flow.e2e.ts`
  (note and the fake model id at approval), `web/e2e/a11y.e2e.ts` green
- [ ] **T9** — review: `reviewer` and `security-reviewer` on the stage's diff; fix what they find
- [ ] **T10** — docs: CHANGELOG (stage 14), README (security and governance), docs/spec.md row 14 and §12
  (`RUN_RETENTION_DAYS` → `RETENTION_DAYS`), DECISIONS (reference format, PII scope helper), plan P11

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q tests/unit/test_doc_refs.py tests/unit/test_governance_docs.py tests/unit/test_model_card.py \
  tests/unit/test_runbooks.py tests/unit/test_guardrails.py
uv run python scripts/model_card.py --check
uv run python evals/rag_ablation.py && uv run python evals/injection_eval.py && uv run python evals/gate.py
cd web && pnpm lint && pnpm typecheck && pnpm test && CI=1 pnpm exec playwright test
```
