# 013 — Security and governance docs: design

## Context
docs/spec.md §12 asks for `docs/security/owasp-llm.md` and `docs/governance/` (model card, risk register, AI Act
assessment, data retention); stage 14's exit criterion is "documents complete, every risk has a test or a
mitigation". The mechanisms exist: `app/guardrails/` (injection heuristics, the `guardrail_check` task, PII
pseudonymisation, contact stripping), `agentkit.context.wrap_untrusted`, the MCP-only `ToolGateway`, least-privilege
tools and `human_approval`, the provenance constraint, the per-run budget, rate limits, retention and `audit_log`.
What is missing is the mapping, and a way to keep it true. The runbooks (spec 012) set the pattern: signals written
in a fixed form that a unit test resolves against the code.

Mapping the mechanisms found one gap that breaks the constitution, so this stage closes it (AC8): the knowledge-graph
tasks (`kg_extraction`, `entity_resolution`, `community_summary`) and the eval `judge` call models outside a graph
node, where `traced` opens the PII redaction scope, so with `--extractor llm` on a cloud provider the candidate's
profile text reaches the provider without pseudonymisation.

## Approach
Five Markdown documents, one reference resolver shared with the runbooks test, one generator, one UI note, and one
helper that opens the PII scope outside a run.

```mermaid
flowchart LR
  D[docs/security + docs/governance] -->|refs| T[tests/unit/test_governance_docs.py]
  R[docs/runbooks] -->|refs| TR[tests/unit/test_runbooks.py]
  T --> DR[tests/unit/doc_refs.py]
  TR --> DR
  DR -->|ast| PY[tests/**/*.py, app/ ...]
  DR -->|it/test titles| TS[web/**/*.test.tsx, web/e2e/*.e2e.ts]
  DR -->|CREATE/DROP TABLE| MIG[db/migrations, app/db.py, checkpointer MIGRATIONS]
  DR -->|AuditEntry action=| AUD[app/, mcp_servers/]
  G[scripts/model_card.py] -->|effective_tasks env={}| M[config/models.yaml]
  G -->|pii.skip_providers| GR[config/guardrails.yaml]
  G -->|between markers| MC[model-card.md]
```

### References
Every document writes what it points at in one of these forms; `tests/unit/doc_refs.py` resolves each one to
`None` (it holds) or a message saying why not. A placeholder (`<…>` in the value) is not a reference.

| Form | Holds when |
|---|---|
| `` `test: tests/<path>.py::<function>` `` / `::<Class>::<method>` | The file is a test module under `tests/` (`test_*.py`), the function is defined at module level (or in a class at module level), its name starts with `test_`, it is not marked `live` (on itself, its class or the module's `pytestmark`) and not skipped unconditionally (`pytest.mark.skip`, `skipif(True)`), and the file is not one of the document tests (`test_governance_docs.py`, `test_model_card.py`, `doc_refs.py`). Parsed with `ast`, so a nested function or a rename fails. |
| `` `test: web/<path>.test.ts(x)::<title>` `` / `web/e2e/<name>.e2e.ts::<title>` | The title is the exact first argument (a string literal) of an `it(`, `test(` or `describe(` call in that file, not `.skip` / `.todo` / `.fixme`. |
| `` `code: <path>` `` / `::<Name>` / `::<Class>.<method>` | The file exists; for Python, `Name` is a function, class or assignment at the module's top level (defined there, not imported) and `method` is defined in that class's body; for any other file the name occurs in it as a whole word. |
| `` `config: <file>#<dotted.key>` `` | The YAML key path exists (as in the runbooks). |
| `` `setting: <NAME>` `` | A field of `app.config.Settings`, or a provider key named in `config/models.yaml` (as in the runbooks). |
| `` `table: <name>` `` | A table the system creates (below). |
| `` `result: <path>` `` | A file tracked by git (`git ls-files --error-unmatch`), not under a `private/` folder. |
| `` `audit: <entity.action>` `` | An action string passed to `AuditEntry` (below). |

The runbooks test keeps its own kinds (`alert`, `metric`, `event`, `log`, `field`, `task`) and takes `config` and
`setting` from `doc_refs`, so the two documents sets cannot disagree on what those forms mean.

**Tables** = `CREATE TABLE [IF NOT EXISTS] <name>` in `db/migrations/*.sql` minus `DROP TABLE` there, plus the
tables `app/db.py` creates (`schema_migrations`), plus those in the installed
`langgraph.checkpoint.postgres.base.BasePostgresSaver.MIGRATIONS` (`checkpoints`, `checkpoint_blobs`,
`checkpoint_writes`, `checkpoint_migrations`). Read from the installed package, so a LangGraph upgrade that adds a
table fails the retention test.

**Audit actions** = every string constant inside the `action=` argument of an `AuditEntry(...)` call in `app/` and
`mcp_servers/` (an `IfExp` contributes both branches); an `action=` with no string constant in it fails the test
("cannot read the action"), so a computed action cannot slip past the catalogue.

### OWASP map (`docs/security/owasp-llm.md`)
Sections `## LLM01: Prompt Injection` … `## LLM10: Unbounded Consumption` with the 2025 titles (LLM01 Prompt
Injection, LLM02 Sensitive Information Disclosure, LLM03 Supply Chain, LLM04 Data and Model Poisoning, LLM05 Improper
Output Handling, LLM06 Excessive Agency, LLM07 System Prompt Leakage, LLM08 Vector and Embedding Weaknesses, LLM09
Misinformation, LLM10 Unbounded Consumption). Each has `### How it shows up here`, `### Mechanisms` (bullets with
`code:` / `config:` refs), `### Tests` (bullets with `test:` refs), `### Residual risk` (bullets naming the risk id
in the register when there is one). The §12 guardrails each appear at least once, checked by named refs:

| Guardrail | Ref the test requires somewhere in the map |
|---|---|
| Input size limit | `config: config/guardrails.yaml#input.max_offer_chars` |
| Offer domain allowlist | `code: mcp_servers/offers/service.py::domain_allowed` |
| Injection heuristics + `guardrail_check` | `code: app/guardrails/injection.py::scan`, `code: app/guardrails/injection.py::screen_offer` |
| Data-block marker neutralisation | `code: agentkit/context/isolation.py::neutralize` |
| PII pseudonymisation | `code: app/guardrails/pii.py::Pseudonymizer` |
| Reviewer grounding check | `code: app/graph/nodes/reviewer.py::deterministic_review` |
| Other people's contact data blocked | `code: app/graph/nodes/reviewer.py::contact_check` |
| Schema validation of model output | `code: agentkit/llm/structured.py` |
| `guardrail_triggered` event | `code: app/guardrails/__init__.py::record_events` |

New tests this stage adds where a mechanism had none (the map found these): the matcher never receives the raw
offer (`_offer_header` / `_requirements_block` keep only the named fields); the shipped `pii.skip_providers` is
exactly the self-hosted / tenant-bound providers; `app/graph/` imports no database or HTTP client (MCP-only); the
research loop refuses a tool name outside the two it offered, if a test shows it does not (otherwise the gap is a
residual risk with its id).

### Risk register (`docs/governance/risk-register.md`)
One `### R<n>: <title>` section per risk with the lines `**Likelihood:**`, `**Impact:**`, `**Owner:**`,
`**Mitigations:**` (bullets with at least one `code:` / `config:` ref), then `**Tests:**` (bullets with `test:` refs)
and/or `**Residual:**` (words). Required ids:

| Id | Risk |
|---|---|
| R1 | The draft claims experience the candidate does not have |
| R2 | The candidate's personal data reaches a model provider unpseudonymised |
| R3 | Other people's contact data (the recruiter's) ends up in the CV or message |
| R4 | Prompt injection through an offer steers the run |
| R5 | Matching is wrong or biased and misleads the candidate |
| R6 | Cost overrun (per run, per rebuild, per month) |
| R7 | Data is kept longer than the retention statement says |
| R8 | A store has no deletion path (tracker applications, legacy ATS tables, traces) |
| R9 | A model provider is down or degraded |
| R10 | A dependency, image or action is compromised |
| R11 | The AI Act or its dates change |
| R12 | A recruiter or agency uses the tool to rank people (Annex III 4(a)) |

Two more found while mapping, recorded with the same fields: R13 every API key sees every run, application and audit
row (no per-key scoping); R14 `options.auto_approve` saves to the tracker without the human step.

### Model card (`docs/governance/model-card.md`)
Hand-written sections (Purpose, Intended users and uses, Out-of-scope uses, Data the models see, Evaluation results
with `result:` refs to committed `evals/results/*.json` and `evals/baseline/*.json`, Known limitations) and a
generated part between `<!-- model-card:begin (generated by scripts/model_card.py --write; edit outside these
markers) -->` and `<!-- model-card:end -->`.

`scripts/model_card.py`:
- `load_models_config(ROOT / "config" / "models.yaml")` and `load_guardrails_config(ROOT / "config" /
  "guardrails.yaml")` explicitly (not the cached getters), so the developer's environment cannot change the table.
- Columns: Task, When it runs, then one per profile — `default` (`effective_tasks(None, env={})`) and every name in
  `profiles` (`effective_tasks(name, env={})`) — each cell the model plus `→` fallback ids. A model whose provider is
  in `pii.skip_providers` carries a † (sent as is: local inference or the customer's own tenant); every other model
  receives pseudonymised text, which a legend under the table states (and says so when `pii.enabled` is off).
- "When it runs" comes from a mapping in the script (`each run`, `indexing`, `evals only`); a task in the config
  without a mapping raises, and the test checks each "each run" task is named in `app/graph/` or `app/guardrails/`,
  each "indexing" task in `kg/`, each "evals only" task in `evals/` (so the mapping cannot go stale silently).
- `--write` rewrites only the generated part through `scripts.cost_model.write_doc(markdown, path, begin, end)`
  (generalised with marker arguments, defaults unchanged); `--check` exits 1 with a diff hint when it differs; the
  unit test calls `table()` and compares.
- The `add-llm-task` skill gets a step: run `scripts/model_card.py --write`.

### AI Act assessment (`docs/governance/ai-act-assessment.md`)
`**Verified on:** YYYY-MM-DD` near the top, then sections `## Roles`, `## Classification`, `## What would change the
classification`, `## Transparency`, `## Other obligations`, `## Sources`. The test checks the sections, that the date
parses and is not in the future, that every bullet under Sources is a Markdown link, and that one links to
`eur-lex.europa.eu`. The law is not re-checked in CI (network): the document says how and when to re-verify (before a
release that changes who uses the tool, and when the register's R11 owner sees a new act in the Official Journal).
Facts were verified on the web on 2026-12-08 and are cited in the document.

### Data retention (`docs/governance/data-retention.md`)
`## Stores`: a table with columns Store, Holds, Kept for, Deleted by, Proof. Database rows start with
`` `table: <name>` ``; "Kept for" is a `setting:`, a `code:` ref for a fixed period (the 24 h orphan-upload sweep),
"until deleted" or "decided outside the system"; "Proof" is a `test:` ref, `no deletion path (R<n>)` with an id in
the register, or `no personal data`. Rows for the upload and profile folders, the caches (process memory, Redis), traces, logs, the browser's
stored API key and the private eval folders. `## Settings` states the defaults (0 = kept until deleted).
`## Audit log`: what a row holds and never holds, its own retention, then a table of `` `audit: <action>` `` | written
by (`code:`) | proof (`test:`), and `### Not audited` listing writes that leave no row, each with a risk id.

### AI note in the UI (AC6)
`web/src/components/AiNote.tsx`: `<div role="note" aria-label="About this draft">` — "Drafted by a model from the
evidence in your profile. Models in this run: {models}. You are the author: check every line before you send it."
With no models known the list is left out; while the draft streams the note says "A model is drafting this" and names
no models, because the run has not called them all yet. The bundled UI (`app/api/static`) shows the same note. `web/src/lib/run.ts::draftModels(run)` returns the sorted keys of
`run.usage.by_model` (empty for a run without usage). The ids are rendered as text nodes (React escapes them), never
through `Markdown` or HTML. `DraftEditor` shows the note above the editor, and the live draft on the run page
(`web/src/app/run/page.tsx`) above the streamed text.
Vitest (`AiNote.test.tsx`, `renderToStaticMarkup`): models listed, none, and an id like `<img src=x onerror=…>` comes
out escaped; `draftModels` on usage with two models and on a run without usage. `flow.e2e.ts` checks the note and the
fake model's id at approval; `a11y.e2e.ts` covers the page with the note.

### PII scope outside a run (AC8)
`app/guardrails/pii.py::pii_scope(foreign_sources=())` — a context manager: when `pii.enabled`, a fresh
`Pseudonymizer` and `redaction_scope(pseudo, pii.skip_providers)`; else nothing. `traced` uses it (no behaviour
change). `kg/extract.py` opens it around each `kg_extraction` call, `kg/build.py` around each `entity_resolution` and
`community_summary` call, `evals/common.py` around each `judge` call. One pseudonymiser per call, as in a node, so a
placeholder never outlives the call that restores it. Test (fake provider, provider not skipped): the prompt the fake
model receives holds `[EMAIL_1]`, not the email, and the returned extraction / summary / verdict holds the original.

## Interfaces
- CLI: `uv run python scripts/model_card.py [--write | --check]`
- Python: `scripts.model_card.table(models: ModelsConfig, pii: PiiConfig) -> str`;
  `scripts.cost_model.write_doc(markdown, path=DOC, begin=BEGIN, end=END)`;
  `app.guardrails.pii.pii_scope(foreign_sources: Sequence[str] = ()) -> ContextManager[None]`;
  `tests.unit.doc_refs.resolve(kind: str, value: str) -> str | None`, `refs(text: str) -> list[tuple[str, str]]`
- React: `<AiNote models={string[]} />`, `draftModels(run: RunDetail): string[]`

## Data
None: documents, a script, a component and a helper. No migration, no new setting.

## Alternatives considered
| Option | Why not |
|---|---|
| Plain prose documents, no test | They drift silently; the runbooks showed a reference test costs little |
| Generate the whole model card | Purpose, limitations and intended use are judgement; only the model table is mechanical |
| A link-checker for the AI Act sources in CI | Network in unit tests, flaky; the date and the re-verify rule are honest about what is checked |
| Watermark the exported CV (Article 50(2)) | See the assessment: the candidate is the author and edits the text; marking plain text is not robust |
| Leave the KG / judge PII gap as a residual risk | It breaks a constitution rule; the fix is a helper the nodes already use |
| One pseudonymiser per rebuild | Placeholders would span calls; per call matches the graph nodes and keeps restore local |

## Risks and mitigations
- The documents claim more than the code does: every mechanism names a ref the test resolves, every risk a test or
  a stated residual; `reviewer` and `security-reviewer` check claims against the code.
- The AI Act changes again: the verification date is in the document with how to re-check; R11 has an owner.
- The note becomes noise: one sentence, shown only with a draft, no dialog.
- Pseudonymised KG extraction loses an entity: contact data is not a skill, employer or project; the rules
  extractor (default) is unchanged and the graph ablation eval runs on the change.

## ADRs
- `docs/adr/0017-candidate-only-scope.md`: the tool serves the candidate's own job search, not recruiters; why
  (AI Act Annex III 4(a), GDPR of third parties), what would have to change to serve recruiters.
- The reference format and the PII scope helper go to `docs/DECISIONS.md`.
