# 005 — Guardrails, prompt-injection evaluation and the eval gate: tasks

- [x] **T1** — guardrail config, `GuardrailEvent`, state field · AC5 · `tests/unit/test_guardrails.py`
- [x] **T2** — PII pseudonymisation + model-layer redaction scope · AC3 · `test_pseudonymizer_round_trip_and_foreign_contacts`, `test_model_layer_redacts_untrusted_providers`, `test_task_agent_prompt_is_redacted`, `test_person_names_with_a_name_finder`, `test_presidio_engine_fails_loudly_when_missing`
- [x] **T3** — injection heuristics, `guardrail_check` task + prompt, `screen_offer` · AC1, AC2 · `test_scan_*`, `test_screen_offer_*`, `test_injection_is_cut_before_extraction_and_recorded`
- [x] **T4** — reviewer contact check · AC4 · `test_reviewer_contact_check`
- [x] **T5** — injection set + `injection_eval.py` · AC6 · results in `evals/results/*-injection.json`
- [x] **T6** — `evals/gate.py`, baselines, `eval-gate.yml` · AC7 · `tests/unit/test_eval_gate.py`
- [x] **T7** — review fixes: paragraph cut + canary metric, invisible characters + NFKC, model clearing limits, hints
  screened, offer contacts foreign in every node, tool-call replay redaction, fresh results dir, golden case count ·
  AC2, AC3, AC6, AC7 · `test_neutralize_cuts_to_the_end_of_the_paragraph`, `test_sanitize_folds_invisible_and_lookalike_characters`,
  `test_model_cannot_clear_hard_rules_or_high_scores`, `test_offer_contacts_are_foreign_outside_the_block`,
  `test_replayed_tool_calls_and_blocks_are_redacted`, `test_structured_output_is_restored`,
  `test_recruiter_contact_never_reaches_the_draft`, `test_job_board_skills_are_screened_with_the_page`,
  `test_blocked_injection_ends_the_run_with_events_and_cost`, `test_flag_policy_keeps_the_text_and_records`,
  `test_long_offer_is_truncated_with_an_event`, `test_guardrail_events_are_span_events`
- [x] **T8** — ADR 0007, CHANGELOG, spec table, plan

## Verification
```bash
uv run pytest -q tests/unit/test_guardrails.py tests/unit/test_eval_gate.py tests/unit/test_graph.py
uv run python evals/injection_eval.py && uv run python evals/gate.py
```
