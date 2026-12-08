# 013 — Security and governance docs: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §12, stage 14  ·  **Owner:** Offer Copilot  ·
**Depends on:** spec 012 complete (stage 13)

## Problem
The system already has guardrails, PII pseudonymisation, least-privilege tools, retention and an audit log, but
nothing maps them to the OWASP Top 10 for LLM Applications, and there is no model card, risk register, AI Act
assessment, data-retention statement or catalogue of what the audit log records. A security reviewer, a client's
compliance officer or the candidate cannot see which risk is covered by which test, what is stored for how long, or
why the AI Act's recruitment high-risk category does not apply. Documents like these rot as the code moves unless a
test ties them to it.

## User stories
- As a security reviewer, I want every OWASP LLM risk mapped to the mechanism that addresses it and the test that
  proves it, so that I can check coverage without reading the code.
- As a client's compliance officer, I want the system's AI Act classification with its reasoning, the dates that
  apply now and the sources they were checked against, so that I can decide whether we may use it.
- As the candidate, I want to know what the tool keeps about me, for how long and how to delete it, and to be told
  plainly that the draft I am about to send was written by a model.
- As a maintainer, I want these documents to fail a test when they drift from the code: a renamed test, a new table
  without a retention rule, a new audited action, a model change the model card does not show.

## Acceptance criteria
All document checks run in `tests/unit/test_governance_docs.py` (and `tests/unit/test_model_card.py`) without keys.
References use the forms in design.md ("References"); a reference only counts if it resolves.

- **AC1 (OWASP map)** — Given `docs/security/owasp-llm.md`, when the document test runs, then it finds one section
  for each of LLM01–LLM10 under the exact 2025 titles, each with the subsections "How it shows up here",
  "Mechanisms" (at least one `code:` or `config:` reference), "Tests" (at least one `test:` reference) and "Residual
  risk" (not empty); and the map cites each §12 guardrail at least once: the input size limit, the offer domain
  allowlist, the injection heuristics and the `guardrail_check` task, data-block marker neutralisation, PII
  pseudonymisation, the reviewer's grounding check, the block on other people's contact data, schema validation of
  model output, and the `guardrail_triggered` event. A risk with no mechanism of its own gets a test for what the
  system does instead (new tests are part of this stage). Given a reference to a renamed test, a nested function, a
  `live` or unconditionally skipped test, a non-test file, the document tests themselves, or a missing file or name,
  when the check resolves it, then it fails and names the reference.
- **AC2 (risk register)** — Given `docs/governance/risk-register.md`, when the document test runs, then every risk
  section R1…Rn has a description, likelihood and impact (low / medium / high), an owner, mitigations with at least
  one `code:` or `config:` reference, and one or more `test:` references or a `Residual:` line that accepts the rest
  in words; and the ids R1–R12 of design.md's table are present (hallucinated experience, PII sent to a provider,
  other people's contact data in the output, prompt injection through an offer, biased or wrong matching, cost
  overrun, data kept longer than stated, a store without a deletion path, a provider outage, a compromised
  dependency, a change in the AI Act, use by a recruiter). This is stage 14's exit criterion: every risk has a test
  or a stated mitigation.
- **AC3 (model card)** — Given `docs/governance/model-card.md`, when the document test runs, then the purpose, the
  intended users and uses, the out-of-scope uses, the data the models see, the evaluation results (each with a
  `result:` reference to a committed file) and the known limitations are present; and the generated table — per
  task: the model and fallbacks in the default profile and in each profile of `config/models.yaml`, whether the
  provider gets pseudonymised data, and when the task runs (each run, indexing, evals only) — equals what
  `scripts/model_card.py` computes from the committed config. When `scripts/model_card.py --check` runs on a stale
  table, then it exits 1; `--write` rewrites only the generated part.
- **AC4 (AI Act assessment)** — Given `docs/governance/ai-act-assessment.md`, when the document test runs, then it
  finds a `**Verified on:** YYYY-MM-DD` line not later than today, the sections Roles, Classification, What would
  change the classification, Transparency, Other obligations and Sources, every source a link and at least one on
  eur-lex.europa.eu. The content (checked by review, not by the test): the application dates as amended by the
  regulations in force on the verification date (each cited); the roles (provider, deployer, Article 2(10) for a
  candidate's own job search); why Annex III point 4(a) does not apply to a tool the candidate uses on themself and
  what would make it apply (a recruiter or agency using it to rank or filter people); Article 5; Article 50 with its
  exceptions; Article 2(12); Article 4; whether the project is placed on the market at all.
- **AC5 (data retention)** — Given `docs/governance/data-retention.md`, when the document test runs, then every table
  the migrations create and do not drop, the table `app/db.py` creates, and the tables of the installed LangGraph
  Postgres checkpointer have a `table:` row, and no row names a table that does not exist; every row says what it
  holds, how long it is kept (a `setting:` such as `RETENTION_DAYS` / `AUDIT_RETENTION_DAYS` /
  `RETENTION_SWEEP_HOURS`, a `code:` reference for a fixed period, or "decided outside the system") and how it is
  deleted, with a `test:` reference for each deletion path, the words "no deletion path" and the risk id that
  records it, or "no personal data" for a store that holds none (schema versions, the taxonomy). The upload and profile folders, the caches (process memory, Redis), traces, logs, the browser's stored
  API key and the private eval folders are listed too. The defaults (0 = kept until deleted) are stated.
- **AC6 (the user is told the draft is AI-written)** — Given a run with a draft (waiting for approval, done or
  rejected), when the run page shows it, then a note labelled "About this draft" (`role="note"`, accessible name)
  says the CV and message were drafted by a model from the profile's evidence, lists the models used in the run as
  plain text, and asks the user to check every line before sending; while the writer streams, the live draft carries
  the same note. A Vitest test renders the note (with models, with none, with a model id that looks like HTML) and
  the helper that picks the models; `flow.e2e.ts` checks the note and a model name at approval; `a11y.e2e.ts` stays
  green.
- **AC7 (audit catalogue)** — Given `docs/governance/data-retention.md` § Audit log, when the document test runs,
  then every action string the code passes to `AuditEntry` (in `app/` and `mcp_servers/`) appears as an `audit:`
  entry with the test that proves the row is written, and no entry names an action the code no longer writes; writes
  that are not audited are listed by name with the risk id that records them.
- **AC8 (PII is pseudonymised outside a run too)** — Given `pii.enabled` and a provider not in `pii.skip_providers`,
  when the knowledge-graph build calls `kg_extraction`, `entity_resolution` or `community_summary`, or an evaluation
  calls `judge`, then the prompt the provider receives holds placeholders instead of the candidate's email, phone and
  profile links, and the result the caller gets back holds the original values (the same guarantee the graph nodes
  have). Given a provider in `pii.skip_providers`, then the text is sent as is.

## Out of scope
- A legal opinion: the AI Act assessment is the project's own reasoning with its sources, not legal advice.
- GDPR work beyond retention (lawful basis, a DPIA, the recruiter data inside offers): named as residual risks.
- Machine-readable marking of the exported CV (Article 50(2)) and an "AI-generated" flag in the REST/GraphQL API:
  assessed in AC4, not built.
- A deletion endpoint for tracker applications: recorded as a risk (R8), not built here.
- New guardrails: gaps found become residual risks or findings; new *tests* of existing mechanisms are in scope.
  The exception is AC8, which applies the existing pseudonymiser where the constitution already requires it.
- Certification work (ISO 42001, SOC 2).

## Constitution check
- [x] LLM calls only through `agentkit.llm` with a named task — no new LLM call
- [x] Data and network access only through MCP tools — unchanged
- [x] Provenance (`chunk_id`) for every fact the feature produces — unchanged; the documents point at the tests that
  check it
- [x] Untrusted input isolated (`<untrusted_offer>`); no write tools for writer/reviewer — unchanged; AC6 renders the
  model names as text
- [x] Testable without API keys (fake provider) — document tests read files and config; AC6 is a Vitest test
- [x] Secrets and private data — the documents name settings and their defaults, never secret values
