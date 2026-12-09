# Blueprint: the agentic SDLC kit

## Problem

Coding agents write code quickly, but without written requirements they build the wrong thing, without project rules
they break the architecture, and without review and measurement nobody can say whether they helped. Rules kept in
several agent-specific files drift apart.

## Shape

- **One constitution, generated rules.** The project's rules live in one document; the files each agent reads
  (`CLAUDE.md`, `AGENTS.md`, Copilot instructions) are generated from it and a test fails when they are stale.
- **Spec before code.** A feature starts as a folder with requirements (acceptance criteria as Given/When/Then),
  a design and small tasks, each naming the criterion it covers and the test that proves it.
- **One task at a time.** The agent implements a task test-first, ticks it and commits; the history shows the
  progress of every spec.
- **Reviewers as subagents.** A constitution reviewer and a security reviewer read each stage's diff; the fix
  commit records how many findings were accepted and rejected as trailers.
- **Hooks for what must never be forgotten:** format and fast tests after an edit, a secret scan before a commit,
  a reminder of the eval gate after a prompt or model change.
- **Measured effect.** A report built from the repository itself: lead time per spec, review findings, the eval
  trend, LLM cost per week and per profile, and pull-request data when asked.

## In this repository

- The constitution and its generator: `doc: docs/constitution.md`, `code: scripts/gen_agent_rules.py::rules`.
- Specs: `dir: specs/000-template` and `code: scripts/new_spec.py::new_spec` (also ADRs:
  `code: scripts/new_spec.py::new_adr`); the process in `doc: docs/agentic-sdlc.md`, the standards for accepting
  agent output in `doc: docs/ai-engineering-standards.md`.
- Claude Code: skills in `dir: .claude/skills`, subagents in `dir: .claude/agents` (for example
  `doc: .claude/agents/reviewer.md` and `doc: .claude/agents/security-reviewer.md`), commands in
  `dir: .claude/commands`, hooks in `code: .claude/hooks/after_edit.py` and `code: .claude/hooks/before_bash.py`.
- Metrics: `dir: agentkit/sdlc` (`code: agentkit/sdlc/git.py::read_commits`,
  `code: agentkit/sdlc/specs.py::spec_progress`) and `code: scripts/sdlc_metrics.py::collect`, writing
  `doc: docs/reports/sdlc-metrics.md`; the decision in `doc: docs/adr/0020-sdlc-metrics-from-the-repository.md`.

## Reuse

1. Write your constitution and copy `code: scripts/gen_agent_rules.py`; run
   `cmd: uv run python scripts/gen_agent_rules.py` after each change.
2. Copy `dir: specs/000-template` and `code: scripts/new_spec.py`; start a feature with
   `cmd: uv run python scripts/new_spec.py "Feature title"`.
3. Copy `dir: .claude` and rewrite the reviewers' checklists against your constitution.
4. Commit with the conventions of `doc: docs/agentic-sdlc.md` (spec number in the subject, review trailers) and
   run `cmd: uv run python scripts/sdlc_metrics.py --write`; add `--github` and `--from-db` when those sources exist.

## Tests

- Generated rules stay current: `test: tests/unit/test_agentic_sdlc.py::test_generated_rule_files_are_up_to_date`.
- Specs and ADRs are numbered: `test: tests/unit/test_agentic_sdlc.py::test_new_spec_and_adr_are_numbered`.
- Hooks: `test: tests/unit/test_agentic_sdlc.py::test_secret_scan_blocks_keys_and_env_files`,
  `test: tests/unit/test_agentic_sdlc.py::test_after_edit_finds_related_unit_tests`.
- Review trailers are counted per spec: `test: tests/unit/test_sdlc_specs.py::test_review_trailers_are_summed_per_spec`.
- Lead time: `test: tests/unit/test_sdlc_specs.py::test_a_done_spec_has_a_lead_time_to_the_commit_that_ticked_the_last_task`.
- Reproducible report: `test: tests/unit/test_sdlc_report.py::test_the_same_inputs_give_the_same_report`.

## Pitfalls

- **Documents that describe the system go stale silently** (DECISIONS 60): cite code, tests and commands in a
  checked form and resolve every reference in a unit test.
- **A count nobody recorded is not zero** (DECISIONS 81): read review findings from trailers in the last
  paragraph only, and report a fix without them as "not recorded".
- **The status line lags the work** (DECISIONS 82): a spec is done when its last task was ticked, not when someone
  later set its status, and specs are read from the committed tree.
- **Cost without its conditions misleads** (DECISIONS 83): group LLM cost by the profile the runs used, and do not
  estimate what was not recorded.
