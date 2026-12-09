# Agentic SDLC

How this repository is built with agents in every role, the conventions that make the work measurable, and what the
measurements can and cannot say. The rules the agents follow are in `doc: docs/constitution.md`; the team rules for
accepting their output are in `doc: docs/ai-engineering-standards.md`. Spec: docs/spec.md §13; feature spec
`doc: specs/016-agentic-sdlc-metrics-and-presales-materials/requirements.md`; decision
`doc: docs/adr/0020-sdlc-metrics-from-the-repository.md`.

## The loop

Every change goes round the same loop. Each step has an owner (a person or an agent) and leaves an artefact that the
next step reads.

| # | Step | Who | Artefact | Mechanism |
|---|---|---|---|---|
| 1 | Constitution | tech lead | the non-negotiable rules | `doc: docs/constitution.md`, rendered into `CLAUDE.md`, `AGENTS.md` and the Copilot instructions by `cmd: uv run python scripts/gen_agent_rules.py` |
| 2 | Spec | analyst + agent | `specs/NNN-<slug>/requirements.md`, `design.md`, `tasks.md` | the `new-spec` skill (`dir: .claude/skills/new-spec`), `code: scripts/new_spec.py` |
| 3 | Spec review | agent | a list of gaps, fixed before any code | the `spec-reviewer` subagent (`doc: .claude/agents/spec-reviewer.md`) |
| 4 | Decision records | tech lead + agent | `docs/adr/NNNN-*.md`, `docs/DECISIONS.md` | the `write-adr` skill (`dir: .claude/skills/write-adr`) |
| 5 | Tasks, one at a time | developer + agent | a test, the code, a ticked task, one commit | the `/implement-task` command (`doc: .claude/commands/implement-task.md`) |
| 6 | Checks while editing | hooks | formatted code, the related unit tests run, no secret committed | `code: .claude/hooks/after_edit.py`, `code: .claude/hooks/before_bash.py` |
| 7 | Review | agents | findings, fixed in a review-fix commit with review trailers | the `reviewer` and `security-reviewer` subagents, the `/review-pr` command |
| 8 | Evals | agent + CI | results in `evals/results/`, the gate's verdict | the `run-evals` skill, `cmd: uv run python evals/gate.py`, the eval-gate workflow |
| 9 | CI | GitHub Actions | lint, types, tests, scans, the AI review on the pull request | `code: .github/workflows/ci.yml`, `code: .github/workflows/ai-review.yml`, `code: .github/workflows/eval-gate.yml` |
| 10 | Release notes | developer + agent | a CHANGELOG entry per stage, the spec marked `implemented` | `doc: CHANGELOG.md` |
| 11 | Measuring | tech lead | `docs/reports/sdlc-metrics.md` | `cmd: uv run python scripts/sdlc_metrics.py --write` |

A spec is accepted before its code is written; a task is ticked only when its tests are green; a stage ends with its
reviews fixed and its CHANGELOG entry.

## Roles

The roles of docs/spec.md §13.3, mapped to what this repository gives each of them.

| Role | Uses AI for | Skills | Subagents | Commands | Hooks and workflows |
|---|---|---|---|---|---|
| Developer | implementing `tasks.md` with Claude Code, Copilot or Cursor; one task, one commit | `add-llm-task` (`dir: .claude/skills/add-llm-task`), `add-mcp-tool` (`dir: .claude/skills/add-mcp-tool`) | `test-writer` (`doc: .claude/agents/test-writer.md`) | `/implement-task` | the edit hook formats and tests (`code: .claude/hooks/after_edit.py`); the commit hook blocks secrets (`code: .claude/hooks/before_bash.py`) |
| Tester / QA | tests from the Given/When/Then criteria; reading eval regressions | `run-evals` (`dir: .claude/skills/run-evals`) | `test-writer`, `eval-analyst` (`doc: .claude/agents/eval-analyst.md`) | `/eval-diff` (`doc: .claude/commands/eval-diff.md`) | the eval gate on pull requests that touch prompts, configuration, the graph, guardrails, `agentkit`, retrieval or evals (`code: .github/workflows/eval-gate.yml`); nightly evals (`code: .github/workflows/evals.yml`) |
| Analyst | specs and their review | `new-spec`, `write-adr` | `spec-reviewer` | — | — |
| Reviewer | constitution and security review before a commit; AI review on the pull request | — | `reviewer` (`doc: .claude/agents/reviewer.md`), `security-reviewer` (`doc: .claude/agents/security-reviewer.md`) | `/review-pr` (`doc: .claude/commands/review-pr.md`) | the AI review (`code: .github/workflows/ai-review.yml`) |
| DevOps | Helm, Terraform and workflows, generated and reviewed by agents | — | `security-reviewer` | — | the deploy checks (`code: .github/workflows/deploy.yml`); scans in CI (`code: .github/workflows/ci.yml`) |
| Tech lead | the constitution, the decisions, measuring the effect | `write-adr` | — | — | `cmd: uv run python scripts/sdlc_metrics.py` |

The agents' rules live in one place: change `doc: docs/constitution.md`, then
`cmd: uv run python scripts/gen_agent_rules.py`; a test fails while the generated files are out of date
(`test: tests/unit/test_agentic_sdlc.py::test_generated_rule_files_are_up_to_date`). The edit hook's choice of
related tests is tested too (`test: tests/unit/test_agentic_sdlc.py::test_after_edit_finds_related_unit_tests`), as
is the secret scan (`test: tests/unit/test_agentic_sdlc.py::test_secret_scan_blocks_keys_and_env_files`).

## Conventions

The metrics read the history, so the history follows a few rules. They cost one line per commit.

**Commit subjects** use Conventional Commits and name the spec and task they belong to:

```text
feat: spec progress from HEAD — status, tasks, lead time to the last tick — spec 016 T2
fix: spec 015 review findings — Azure endpoint required, per-pod credentials — T10
docs: stage 16 wrap-up — CHANGELOG, README on Azure, spec row 16 — spec 015 T11
```

- `spec NNN` anywhere in the subject ties the commit to `specs/NNN-*/` (word-bounded: `spec 0011` is not spec 001).
- A **review-fix commit** is a `fix:` commit (`fix(scope):` and `fix!:` too) that names its spec and contains the word
  `review`. It holds the fixes for one round of review findings.

**Trailers** go in the message's last paragraph, one per line, together with `Co-Authored-By`. Git reads trailers
only there: a `Review-Accepted` line in a paragraph above another one is body text and is not counted.

```text
fix: spec 015 second review — evals key of its own, SDK check — T10

Why each finding was fixed or rejected, in prose.

Review-Accepted: 7
Review-Rejected: 0
Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
```

- `Co-Authored-By` names the agent that took part. It marks the commit as agent-assisted.
- `Review-Accepted: <n>` counts the findings fixed in this commit; `Review-Rejected: <n>` counts those checked and
  judged wrong or not worth changing, each with its reason in the body. Both are written on every review-fix commit,
  0 included: a missing pair reads as "not recorded", never as zero.

**Tasks** in `tasks.md` are top-level checkboxes with a bold label (`- [x] **T3** — …`); the spec is done when every
one is ticked, and the commit that ticked the last of them ends its lead time. The spec template asks for the review
task and its trailers (`doc: specs/000-template/tasks.md`).

**Status.** `requirements.md` starts with `**Status:** draft | accepted | implemented`. Set `implemented` with the
last task; the report flags a done spec whose status was forgotten.

## Measuring

`cmd: uv run python scripts/sdlc_metrics.py --write` regenerates `docs/reports/sdlc-metrics.md` from the
repository at `HEAD`. Run it by hand at the end of a stage, from a full clone (a shallow one is reported as partial).
The generic part is `dir: agentkit/sdlc` (git, specs, GitHub, the report), usable in any repository that follows the
conventions above; the script adds this application's eval results and run costs.

The two optional sources read with the least access they need. `--github` reads `GITHUB_TOKEN` from the
environment: a fine-grained token with read access to pull requests and metadata, or the GitHub CLI's own token
(`cmd: gh auth token`) set in the environment, never typed where others can see it or left in shell history. `--from-db`
reads `DATABASE_URL` and opens a read-only session with a 30-second statement limit; give it a read-only role on
`runs` rather than the application's own credentials.

| Number | Where it comes from | What it says | What it cannot say |
|---|---|---|---|
| Agent-assisted share | `Co-Authored-By` trailers matching `claude`, `copilot`, `codex`, `cursor` (`--ai-pattern` to change) | how much of the work was done with an agent | who wrote which line, or how much a person reviewed |
| Tests share | lines added in test files against other code files | whether tests keep pace with the code | whether the tests are good |
| Spec lead time | first commit touching the spec folder to the commit that ticked its last task | elapsed time from specification to done | effort: it includes waiting, other work and nights |
| Review findings | `Review-Accepted` and `Review-Rejected` on review-fix commits | how much the reviewers found and how much of it held | the findings' weight; most reviews before the convention (it began with spec 015's second review) were not recorded |
| Pull requests (`--github`) | GitHub GraphQL: merged pull requests, reviews and threads | lead time from first commit to merge; how many an AI reviewer looked at; its threads addressed or left open | anything about reviews done before the pull request (the subagents') |
| Eval trend | `evals/results/` chosen by the gate's own rule | whether quality holds against the baselines over time | quality on cases the golden set does not have |
| LLM cost (`--from-db`) | `runs.cost_usd` in Postgres; the cost model's estimate beside it | spend per week and per run by profile and mode | the development agents' own spend (Claude Code, Copilot): take it from the provider's usage export |

Two cautions hold for every number. One history is not a baseline: compare a team with itself over time, not with
another team. And a number is only as good as the convention behind it: a commit that does not name its spec, or a
trailer outside the last paragraph, is not counted, and the report cannot tell.

The report is tested end to end on throw-away repositories
(`test: tests/unit/test_sdlc_report.py::test_the_same_inputs_give_the_same_report`,
`test: tests/unit/test_sdlc_specs.py::test_review_trailers_are_summed_per_spec`,
`test: tests/integration/test_sdlc_cost.py::test_cost_per_week_and_per_profile`).
