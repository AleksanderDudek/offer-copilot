# Risk register

The risks of running Offer Copilot, each with its likelihood and impact (low / medium / high) after the mitigations
that exist today, an owner, the mitigations with the code that implements them, the tests that prove them, and what
is accepted as residual. `tests/unit/test_governance_docs.py` checks the fields and resolves every reference (forms
in the [OWASP map](../security/owasp-llm.md)). Stage 14's exit criterion: every risk has a test or a stated residual.

Owners are roles: the **maintainer** changes the code and the configuration; the **deployer** runs an instance (keys,
database, provider accounts, retention settings); the **candidate** uses it for their own job search.

Review this register when a stage changes what the system stores, which models it calls, who uses it, or how it is
deployed; the AI Act entry (R11) also when the Official Journal publishes an amendment.

### R1: The draft claims experience the candidate does not have
**Likelihood:** medium
**Impact:** high
**Owner:** maintainer
**Mitigations:**
- The writer's only facts are the matched evidence and the base CV: `code: prompts/writing/v1.md`,
  `code: app/graph/nodes/writer.py::writer`.
- A requirement the matcher marks as met without cited evidence becomes "missing":
  `code: app/graph/nodes/profile_matcher.py::build_report`.
- The reviewer checks grounding and coverage and sends the draft back (twice at most):
  `code: app/graph/nodes/reviewer.py::deterministic_review`, `code: app/graph/nodes/reviewer.py::reviewer`.
- The candidate approves, edits or rejects every draft; the page says a model wrote it:
  `code: app/graph/nodes/approval.py::human_approval`, `code: web/src/components/AiNote.tsx::AiNote`.
- The golden set measures grounding with a judge (threshold 0.95); every PR that changes prompts, configuration, the graph, guardrails, retrieval or evaluations runs a smoke subset
  when the CI has a model key (forks get none; without one the gate checks the heuristics and retrieval only):
  `code: evals/common.py::THRESHOLDS`.
**Tests:**
- `test: tests/unit/test_graph.py::test_review_loop_is_capped_at_two_rounds`
- `test: tests/unit/test_graph.py::test_happy_path_url_to_interrupt_then_approve_with_edits`
- `test: tests/unit/test_workflows.py::test_the_pr_gate_runs_and_requires_the_golden_smoke_subset`
- `test: web/src/components/AiNote.test.tsx::says the draft is a model's and names the models`
**Residual:** a fluent but subtly overstated sentence can pass the reviewer and the judge; the candidate is the last
check, and the note asks them to read every line.

### R2: The candidate's personal data reaches a model provider unpseudonymised
**Likelihood:** low
**Impact:** high
**Owner:** maintainer
**Mitigations:**
- Emails, phone numbers, PESEL, IBANs and profile links are replaced with placeholders before any call to a provider
  outside `config: config/guardrails.yaml#pii.skip_providers`, in graph nodes and in calls outside a run (knowledge
  graph, eval judge): `code: app/guardrails/pii.py::Pseudonymizer`, `code: app/guardrails/pii.py::pii_scope`,
  `code: app/graph/nodes/common.py::traced`.
- The `local` profile runs every task on Ollama with no cloud fallback: `config: config/models.yaml#profiles.local`.
**Tests:**
- `test: tests/unit/test_guardrails.py::test_model_layer_redacts_untrusted_providers`
- `test: tests/unit/test_guardrails.py::test_calls_outside_a_run_are_pseudonymised`
- `test: tests/unit/test_guardrails.py::test_shipped_policy_trusts_only_self_hosted_providers`
- `test: tests/unit/test_llm_config.py::test_local_profile_is_fully_offline`
**Residual:** names, employers, dates and the CV's content go to the provider as they are (the task needs them);
person names are masked only with the optional Presidio engine. The provider's own retention applies: choose one
with a zero-retention agreement or the `local` profile for sensitive profiles. Trust follows the provider's name:
an `ollama` model with a `-cloud` tag, or an Ollama or vLLM base URL that points off the machine, is still sent the
profile unpseudonymised; the deployer who changes those keeps them local.

### R3: Other people's contact data ends up in the CV or the message
**Likelihood:** low
**Impact:** medium
**Owner:** maintainer
**Mitigations:**
- Contact data found in the offer comes back from the model as `[contact removed]`:
  `code: app/guardrails/pii.py::Pseudonymizer.restore`.
- The reviewer blocks a draft with contact data that is not the candidate's:
  `code: app/graph/nodes/reviewer.py::contact_check`, `config: config/guardrails.yaml#output.foreign_contacts`.
**Tests:**
- `test: tests/unit/test_graph.py::test_recruiter_contact_never_reaches_the_draft`
- `test: tests/unit/test_guardrails.py::test_reviewer_contact_check`
**Residual:** a recruiter's name (not a contact detail) can appear in the message, as in any cover letter. The offer
itself, with the recruiter's data, is stored in the run until it is deleted (see R7).

### R4: Prompt injection through an offer steers the run
**Likelihood:** medium
**Impact:** medium
**Owner:** maintainer
**Mitigations:**
- Untrusted block, sanitising, heuristics, a model second opinion on flagged text, and the cut / block / flag policy:
  `code: agentkit/context/isolation.py::wrap_untrusted`, `code: app/guardrails/injection.py::screen_offer`,
  `config: config/guardrails.yaml#injection.action`.
- The matcher never sees the raw offer; the writer writes from evidence; nothing is saved without the candidate:
  `code: app/graph/nodes/profile_matcher.py::_offer_header`.
- The injection evaluation is gated on every PR that changes prompts, configuration, the graph, guardrails, retrieval or evaluations: `code: evals/injection_eval.py::run_heuristics`.
**Tests:**
- `test: tests/unit/test_guardrails.py::test_scan_flags_injections`
- `test: tests/unit/test_guardrails.py::test_model_cannot_clear_hard_rules_or_high_scores`
- `test: tests/unit/test_graph.py::test_injection_is_cut_before_extraction_and_recorded`
- `test: tests/unit/test_graph.py::test_matcher_never_sees_the_raw_offer`
**Residual:** paraphrased instructions and other languages slip past the heuristics (three known misses in the
evaluation set); the effect is bounded by what the offer can reach (extraction and the writer's brief). Requirement
names come from the offer and reach the matcher's and the writer's prompts outside the `<untrusted_offer>` block:
each is one line of at most 80 characters, without angle brackets, and escaped, so it cannot close the block or
open a new one, but its words are still read.

### R5: Matching is wrong or biased and misleads the candidate
**Likelihood:** medium
**Impact:** medium
**Owner:** maintainer
**Mitigations:**
- Evidence-based statuses with graph paths for transferable skills; the overall score is computed, not asked of a
  model: `code: app/models/schemas.py::compute_overall_score`, `code: kg/graph_retrieval.py`.
- Skills merge through a reviewed taxonomy: `code: kg/taxonomy.py::Taxonomy`.
- The golden set measures status accuracy per requirement; the retrieval ablation runs nightly:
  `code: evals/rag_ablation.py`.
**Tests:**
- `test: tests/unit/test_schemas.py::test_overall_score_caps_by_status_and_weights_nice_to_have`
- `test: tests/unit/test_kg_build.py::test_resolution_merges_by_taxonomy_and_punctuation_keeps_distinct_skills`
- `test: tests/unit/test_graph.py::test_assessment_matched_by_order_when_model_renames_items`
**Residual:** the score reflects the profile's documents, not the person: a skill the candidate never wrote down is
"missing". The tool advises the candidate only; it never ranks people (see R12).

### R6: Cost overrun
**Likelihood:** low
**Impact:** medium
**Owner:** deployer
**Mitigations:**
- A budget per run and per profile rebuild, an estimate before a run, model slots per provider, timeouts and token
  caps per task: `setting: MAX_COST_PER_RUN_USD`, `setting: MAX_COST_PER_REBUILD_USD`,
  `code: agentkit/llm/usage.py::RunBudget`, `code: agentkit/llm/concurrency.py::provider_slot`.
- Rate limits per key; the nightly golden set has a spend cap: `code: app/api/ratelimit.py`,
  `code: .github/workflows/evals.yml`.
- The cost model shows what a run and a month cost per profile: `code: scripts/cost_model.py`.
**Tests:**
- `test: tests/unit/test_graph.py::test_budget_stops_the_run`
- `test: tests/unit/test_concurrency.py::test_budget_is_checked_again_after_waiting_for_a_slot`
- `test: tests/integration/test_api_access.py::test_rate_limits`
- `test: tests/unit/test_workflows.py::test_evals_run_nightly_with_defaults_and_a_guarded_golden_step`
**Residual:** no monthly cap in the code; set spend limits in the provider's console. The limiter fails open when
Redis is down.

### R7: Data is kept longer than the retention statement says
**Likelihood:** low
**Impact:** medium
**Owner:** deployer
**Mitigations:**
- A sweep deletes finished runs (with events and checkpoints) and old audit rows on the deployer's schedule, and
  orphaned uploads after a day: `setting: RETENTION_DAYS`, `setting: AUDIT_RETENTION_DAYS`,
  `code: app/services/retention.py::RetentionService`.
- The [data retention statement](data-retention.md) lists every table and store; a test fails when a new table has no
  row there.
**Tests:**
- `test: tests/integration/test_audit.py::test_sweep_only_old_finished_runs`
- `test: tests/integration/test_api_uploads.py::test_retention_sweep`
**Residual:** both day settings default to 0 (kept until deleted): a deployer who handles other people's data must
set them.

### R8: A store has no deletion path
**Likelihood:** high
**Impact:** medium
**Owner:** maintainer
**Mitigations:**
- Runs, uploads and the profile can be deleted through the API, each delete audited:
  `code: app/services/runs.py::RunManager.delete`, `code: app/services/profile.py::ProfileService.delete_profile`.
**Tests:**
- `test: tests/integration/test_audit.py::test_delete_run_keeps_audit`
- `test: tests/integration/test_api_profile.py::test_delete_profile`
**Residual:** tracker applications (with the CV and message) have no delete endpoint and are not swept; the legacy ATS
import tables are kept; traces live as long as the tracing backend keeps them. Delete them in the database or the
backend until the API has a path (accepted for a single-candidate deployment).

### R9: A model provider is down or degraded
**Likelihood:** medium
**Impact:** medium
**Owner:** deployer
**Mitigations:**
- Retries with timeouts, then fallback models per task: `code: agentkit/llm/structured.py`,
  `config: config/models.yaml#tasks.writing.fallbacks`.
- A failed run keeps its checkpoint and can be retried; alerts and runbooks cover provider errors:
  `code: app/services/runs.py::RunManager.retry`, `doc: docs/runbooks/provider-errors.md`.
**Tests:**
- `test: tests/unit/test_llm_router.py::test_fallback_after_simulated_429`
- `test: tests/unit/test_llm_router.py::test_all_models_failed`
**Residual:** a profile whose fallbacks are on the same provider shares its outage; the `local` profile has no
fallback.

### R10: A dependency, image or action is compromised
**Likelihood:** low
**Impact:** high
**Owner:** maintainer
**Mitigations:**
- Locked installs, `pip-audit`, SAST, secret and image scans, an SBOM, Actions pinned to commits:
  `code: .github/workflows/ci.yml`, `code: .github/dependabot.yml`, `code: uv.lock`.
**Tests:**
- `test: tests/unit/test_ci_security.py::test_ci_audits_and_scans_the_build`
- `test: tests/unit/test_workflows.py::test_third_party_actions_are_pinned_to_a_commit`
**Residual:** base images are pinned by tag, not digest; Dependabot does not propose Python or npm updates.

### R11: The AI Act or its dates change
**Likelihood:** medium
**Impact:** medium
**Owner:** maintainer
**Mitigations:**
- The [AI Act assessment](ai-act-assessment.md) records the date it was verified and its sources, and says what
  would change the classification: `doc: docs/governance/ai-act-assessment.md`.
- The transparency obligation in force (Article 50) is met in code, so a change to its scope starts from working
  behaviour: every draft says a model wrote it and which models ran, `code: web/src/components/AiNote.tsx::AiNote`.
**Residual:** the law is not re-checked automatically; the owner re-verifies before a release that changes who uses
the tool, and when an amendment is published.

### R12: A recruiter or agency uses the tool to rank people
**Likelihood:** low
**Impact:** high
**Owner:** deployer
**Mitigations:**
- The tool works on one profile, the candidate's own; it has no way to compare candidates or rank them:
  `code: db/migrations/001_profile.sql`, `doc: docs/adr/0017-candidate-only-scope.md`.
**Residual:** a deployer could load someone else's CV as "the profile". That use is out of scope, would make the
deployer a deployer of a high-risk system (Annex III point 4(a)) and is not supported.

### R13: Every API key sees every run, application and audit row
**Likelihood:** medium
**Impact:** medium
**Owner:** deployer
**Mitigations:**
- Keys are for one candidate's own devices and integrations; every audited write (a decision, a tracker change, an
  upload, a deletion) records the key's principal: `code: app/api/deps.py::guard`, `code: app/audit.py::record`.
**Tests:**
- `test: tests/integration/test_graphql.py::test_access_and_limits`
**Residual:** no per-key scoping: do not hand a key to anyone who should not see everything. Reads (runs,
applications, the audit log, over REST or GraphQL) are not audited, so what a leaked key read leaves no trace.

### R14: `options.auto_approve` saves to the tracker without the human step
**Likelihood:** low
**Impact:** medium
**Owner:** maintainer
**Mitigations:**
- Off by default and the UI never sets it; the tracker write is still audited (`application.created`):
  `code: app/services/runs.py::RunOptions`, `code: mcp_servers/tracker/service.py`.
**Tests:**
- `test: tests/unit/test_graph.py::test_auto_approve_option_skips_interrupt`
**Residual:** an API caller can opt in; the draft is saved, not sent, and the candidate can still change its status.
