# 016 — Agentic SDLC metrics and presales materials: tasks

One task at a time: test first, then code, then tick the box and commit.

- [x] **T1** — `agentkit/sdlc/git.py` and `activity.py`:
  - `window` and `read_commits`: one `git log` with control-character separators and `--numstat`, giving trailers,
    merges and lines per file; the window in UTC, git given Unix seconds;
  - `is_shallow`;
  - `weekly`: per ISO week of the UTC date, the agent-assisted share and test against code lines; merges skipped.

  Covers AC2 and AC7 (shallow). Tests (`tests/unit/test_sdlc_git.py`, on a temporary repository with dated
  commits):
  - `::test_commits_carry_subject_trailers_and_lines` (a subject with `|`, quotes and Unicode);
  - `::test_weeks_count_agent_assisted_commits_and_test_lines`;
  - `::test_merges_and_non_code_files_are_not_counted`;
  - `::test_the_window_and_weeks_are_utc_whatever_the_time_zone` (a commit at 01:30+02:00 on a Monday, `TZ` set to
    `Asia/Tokyo`, `--since` and `--until` on either side of it);
  - `::test_the_window_is_half_open_in_utc`;
  - `::test_custom_ai_patterns_replace_the_defaults`;
  - `::test_a_shallow_clone_is_detected`.
- [x] **T2** — `agentkit/sdlc/specs.py`: `spec_progress` from `HEAD`, covering the status line, tasks done and total,
  the first commit and the done commit under any slug (`git cat-file --batch` over the versions of `tasks.md`), the
  commits naming the spec, review-fix commits and the review trailers. Covers AC1 and AC3. Tests
  (`tests/unit/test_sdlc_specs.py`):
  - `::test_a_done_spec_has_a_lead_time_to_the_commit_that_ticked_the_last_task` (reopened by a new task, then
    reworded after; the template skipped);
  - `::test_a_spec_in_progress_has_none`;
  - `::test_done_without_the_status_is_flagged` (written and finished in one commit: lead time 0);
  - `::test_a_status_quoted_in_prose_is_not_the_status`;
  - `::test_bold_labelled_tasks_count` (`**T1b**` and `**Review**` lines; indented checkboxes do not);
  - `::test_specs_are_read_from_head` (an uncommitted folder and an uncommitted tick do not count);
  - `::test_a_renamed_folder_keeps_its_history`;
  - `::test_counts_are_windowed_but_lead_time_uses_the_whole_history`;
  - `::test_review_trailers_are_summed_per_spec` (trailers in the same block as `Co-Authored-By`);
  - `::test_a_review_fix_without_trailers_is_not_recorded` (and trailers in a paragraph above another one);
  - `::test_partly_recorded_reviews_say_how_many`;
  - `::test_review_fix_needs_fix_review_and_the_spec_number` (parametrised, `fixup!` and `fixture:` included).
- [x] **T3** — `agentkit/sdlc/github.py`: GraphQL search pages of merged pull requests, giving lead time p50 and p90,
  the AI review share, threads addressed or open, and the counts cut short (`not_read`, `truncated`). An
  `Unavailable` reason on non-200 statuses, rate limits, GraphQL errors and transport errors; no request without a
  token. Covers AC4. Tests (`tests/unit/test_sdlc_github.py`, with `respx`):
  - `::test_pull_requests_are_paged_until_the_search_is_exhausted`;
  - `::test_ai_review_share_and_thread_outcomes` (logins with and without `[bot]`, either case);
  - `::test_merges_outside_the_window_are_dropped`;
  - `::test_search_cap_and_truncated_pull_requests_are_reported`;
  - `::test_errors_make_the_section_unavailable_without_the_token` (parametrised: 401, 403, 502, rate limit,
    GraphQL error, no JSON, network; the token absent from the reason and the logs);
  - `::test_no_token_means_no_request`;
  - `::test_percentiles_interpolate`.
- [ ] **T4** — `agentkit/sdlc/report.py`, `evals/gate.py`, `scripts/cost_model.py` and `scripts/sdlc_metrics.py`:
  - the report dataclasses, `to_dict` and `render_markdown`;
  - `gate.matches` extracted and used by `gate.newest`; `FINISHED_STATUSES` extracted and used by `usage_from_db`;
  - `eval_trend` from results and baselines;
  - cost per week and per profile and mode from `runs`, with the cost model's estimate;
  - the CLI;
  - `docs/reports/sdlc-metrics.md` generated for this repository.

  Covers AC3 (rendering), AC4 (the command's side), AC5, AC6 and AC7. Tests:
  - `tests/unit/test_sdlc_report.py::test_eval_trend_follows_the_gate_rules`;
  - `::test_eval_trend_counts_missing_values_and_keeps_baselines_apart` (a newest result without the value: newest
    "missing", the check failed);
  - `::test_findings_render_no_review_not_recorded_and_partial`;
  - `::test_lead_time_renders_same_commit_minutes_hours_and_days`;
  - `::test_unavailable_sources_are_named_with_their_reason`;
  - `::test_the_same_inputs_give_the_same_report` (another `TZ`, `--generated-at` without `--until`);
  - `::test_json_prints_the_same_data_and_exits_0`;
  - `::test_bad_arguments_exit_2` (parametrised: a bad date, `--since` after `--until`, a bad time);
  - `::test_write_replaces_the_report`;
  - `::test_a_shallow_clone_is_marked_partial`;
  - `::test_github_is_called_only_with_the_flag` (`GITHUB_TOKEN` set: no call without the flag, one with it);
  - `::test_bare_github_takes_the_slug_from_origin` (parametrised: an https and an ssh GitHub origin, a GitLab
    origin, no origin);
  - `::test_without_since_pull_requests_start_at_the_first_commit`;
  - `::test_the_token_is_in_neither_the_report_nor_the_json`;
  - `::test_from_db_without_database_url_is_unavailable`;
  - `tests/unit/test_eval_gate.py::test_matches_is_what_newest_uses`;
  - `tests/integration/test_sdlc_cost.py::test_cost_per_week_and_per_profile` (the session in `Asia/Tokyo`; a run at
    01:30+02:00 on a Monday, an unrecorded profile, a run with overrides, a profile no longer configured, a quick
    run, runs on either side of the window);
  - `::test_an_unreachable_database_leaves_the_rest` (neither the address nor its password in the report or the
    JSON).
- [ ] **T5** — conventions and the process documents:
  - a review task line in `specs/000-template/tasks.md` asking for the review trailers;
  - the metrics command in `docs/constitution.md`, then `scripts/gen_agent_rules.py`;
  - the `cmd:`, `route:` and `dir:` reference kinds in `tests/unit/doc_refs.py`, and `tests/unit/test_sdlc_docs.py`
    in its `SELF`;
  - `docs/agentic-sdlc.md` and `docs/ai-engineering-standards.md`.

  Covers AC8 and AC11. Tests:
  - `tests/unit/test_doc_refs.py::test_command_references` (parametrised: a script with flags and positional
    arguments, an unknown flag, `python -m`, a make target, compose with `-f`, `--profile` and services, an unknown
    service, a pnpm script after `cd web &&`, `git`, an unknown command);
  - `tests/unit/test_doc_refs.py::test_route_references` (an API route with a path parameter, a web page, a missing
    one);
  - `tests/unit/test_doc_refs.py::test_dir_references`;
  - `tests/unit/test_sdlc_docs.py::test_process_docs_have_their_sections`;
  - `::test_process_docs_reference_what_exists`;
  - `::test_no_command_or_route_escapes_the_check` (over every document of this spec, as T6 and T7 add them);
  - `::test_every_critical_path_exists`;
  - `::test_the_template_asks_for_review_trailers`;
  - `::test_the_agent_rules_carry_the_metrics_command` (`scripts/sdlc_metrics.py` in what `gen_agent_rules`
    renders);
  - `tests/unit/test_agentic_sdlc.py::test_generated_rule_files_are_up_to_date`.
- [ ] **T6** — presales: `docs/presales/discovery-template.md`, `workshop-agenda.md` and `demo-script.md`. Covers
  AC9. Tests:
  - `tests/unit/test_sdlc_docs.py::test_discovery_covers_every_area`;
  - `::test_the_workshop_takes_two_hours`;
  - `::test_the_demo_has_seven_steps_in_ten_to_twelve_minutes` (each step with Show, Say, the command or page, and a
    fallback);
  - `::test_presales_docs_reference_what_exists`.
- [ ] **T7** — blueprints: `docs/blueprints/README.md` and the four blueprints. Covers AC10. Tests:
  - `tests/unit/test_sdlc_docs.py::test_the_blueprint_index_links_every_blueprint`;
  - `::test_every_blueprint_has_its_sections`;
  - `::test_blueprints_reference_what_exists`.
- [ ] **T8** — review:
  - run the `reviewer` and `security-reviewer` subagents on the stage's diff and fix their findings;
  - put `Review-Accepted` and `Review-Rejected` trailers on every review-fix commit, 0 included, in the block with
    `Co-Authored-By`;
  - regenerate the report.
- [ ] **T9** — wrap-up:
  - specs 007–010: status `implemented` (their tasks are done; the done commit, not this one, ends their lead time);
  - CHANGELOG (v3 · stage 17);
  - README (the SDLC, presales and blueprint links);
  - `docs/spec.md` row 17;
  - DECISIONS;
  - plan P14 ticked;
  - spec status `implemented`.

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
uv run pytest -q
uv run python scripts/sdlc_metrics.py --write    # regenerates docs/reports/sdlc-metrics.md
```
