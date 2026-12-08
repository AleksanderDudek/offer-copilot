# 006 — Offer documents over MCP, legacy ATS adapter, MCP standards: tasks

- [x] **T1** — `parse_upload`, `parse_document`, `parse_offer` alias · AC1 · `test_parse_document_needs_exactly_one_input`,
  `test_parse_upload_formats`, `tests/integration/test_offer_uploads.py::test_parse_document_reads_uploads`
- [x] **T2** — `file_ref` in state, supervisor and analyst · AC2 · `test_uploaded_file_is_read_through_mcp`,
  `test_unreadable_upload_is_a_user_facing_error`
- [x] **T3** — anti-corruption layer + CSV reading · AC3 · `test_acl_maps_legacy_records`,
  `test_acl_rejects_with_readable_reasons`, `test_sample_export_cp1250_rows_rejects_and_duplicates`,
  `test_older_duplicate_does_not_win`, `test_export_format_errors`
- [x] **T4** — SOAP client + mock + WSDL · AC5 · `test_soap_round_trip_against_the_mock`,
  `test_soap_faults_become_readable_errors`, `test_envelope_escapes_and_parser_refuses_entities`,
  `test_unreachable_soap_is_transient`
- [x] **T5** — retry + circuit breaker · AC5 · `test_retry_recovers_from_a_blip`,
  `test_breaker_opens_fails_fast_and_half_opens`, `test_answers_are_not_failures`
- [x] **T6** — export sources (local, SFTP) + confinement · AC4 · `test_export_paths_are_confined`,
  `test_symlink_out_of_the_export_dir_is_refused`, `test_export_source_from_url`, `test_unreachable_sftp_is_transient`;
  manual: real `atmoz/sftp` container (4 items, 3 rejected, 1 duplicate, confinement holds)
- [x] **T7** — idempotent import, audit, fallback, MCP tools · AC4, AC5 · `test_import_is_idempotent_and_audited`,
  `test_newer_export_updates_older_cannot_roll_back`, `test_live_status_and_fallback_to_the_export`,
  `test_mcp_tools_over_stdio`
- [x] **T8** — MCP HTTP auth + Host allow-list · AC6 · `tests/unit/test_mcp_auth.py`
- [x] **T9** — compose profile `legacy`, `.env.example`, `.mcp.json`, `docs/mcp-standards.md`, ADR 0016,
  DECISIONS 38–40, CHANGELOG, spec table, plan · AC7
- [x] **T10** — review fixes: linear HTML sniffing (ReDoS), undated rows never win, concurrent imports of one file,
  SFTP symlink confinement on the resolved path, no fault text / long values in messages, decode and CSV errors
  mapped, trial-slot ownership, 4xx not retried, streamed size cap, config errors (host key, login), import
  actor, fail-closed HTTP auth, websockets and duplicate headers refused, mock SOAP without `.env` · AC1, AC4–AC6 ·
  `test_html_sniffing_is_linear_on_hostile_comments`, `test_undated_row_cannot_roll_back_a_dated_status`,
  `test_concurrent_imports_of_one_file_report_instead_of_failing`, `test_older_or_undated_duplicate_does_not_win`,
  `test_hostile_values_are_quoted_short`, `test_fault_text_never_reaches_messages`, `test_http_errors_without_xml`,
  `test_export_format_errors`, `test_only_the_trial_call_frees_the_trial_slot`,
  `test_duplicate_headers_and_websockets_are_refused`, `test_http_transport_without_token_refuses_to_start`;
  manual: real `atmoz/sftp` with symlinks out of the export directory (refused), wrong password and unknown host
  key (configuration errors)

## Verification
```bash
uv run pytest -q tests/unit/test_legacy_ats.py tests/unit/test_mcp_auth.py tests/unit/test_offers.py \
  tests/integration/test_legacy_ats.py tests/integration/test_offer_uploads.py
docker compose --profile legacy config --services
```
