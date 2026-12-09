# 016 — Agentic SDLC metrics and presales materials: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §13.3, §13.5, §13.6, §19, stage 17  ·  **Owner:** Offer Copilot  ·
**Depends on:** spec 015 complete (stage 16)

## Problem
The repository is built with agents in every role: specs, skills, subagent reviews, hooks, an AI review in CI and an
eval gate. Nothing measures what that buys. "How do you measure the effect of AI in delivery?" has no answer backed
by data. The way of working lives in `CLAUDE.md` and the skills, not in a document a team lead or a client can read.
A presales conversation (discovery, a workshop, a ten-minute demo) also has no prepared material, and the reusable
parts (`agentkit`, the eval gate, the MCP gateway) are not written up for another project to lift.

## User stories
- As a tech lead, I want one command that turns the repository's history, its eval results and its run costs into a
  report: lead time per spec, how much work was agent-assisted, review findings accepted and rejected, the eval
  trend, and LLM cost per week and per profile. Then the effect of AI in the SDLC is a number I can show and track.
- As a team member, I want the way of working (`docs/agentic-sdlc.md`) and its rules
  (`docs/ai-engineering-standards.md`) written down: when accepting agent output without line-by-line review is
  fine, which paths always need a human, how prompts and LLM tasks change. Then I follow the rules without reading
  every skill.
- As a presales engineer, I want a discovery template, a two-hour workshop agenda and a 10–12 minute demo script that
  run against this repository as it is. Then a client meeting needs no preparation beyond `docker compose up`.
- As an engineer on another project, I want blueprints for the reusable parts, each naming the code and the tests to
  copy. Then I can lift a part without reverse-engineering it.

## Definitions
These hold in every criterion below.
- **The repository** is the commit checked out (`HEAD`). Spec folders and their files are read from `HEAD`, not the
  working tree, so the same commit gives the same report, and uncommitted edits do not count.
- **The window.** `--since S --until U` is the half-open UTC interval `[S 00:00Z, U+1 day 00:00Z)`. With no
  `--since`, it starts at the first commit. `--until` defaults to the UTC date of `--generated-at` when that is
  given, and to today (UTC) otherwise. A commit falls in the window by its committer date converted to UTC, whatever
  its own offset and the machine's time zone.
- **ISO week.** A commit's week is the ISO week (`2026-W50`) of its committer date in UTC; a run's, of its
  `created_at` in UTC.
- **A spec names itself** in a commit subject as `spec NNN` (word-bounded, case-insensitive).
- **A review-fix commit** of spec NNN is a commit that names spec NNN, whose subject matches `^fix(\(…\))?!?:` and
  contains the word `review`, both case-insensitive (`fix: spec 015 review findings`, `fix(web): … — spec 011
  review`; not `fixup!` or `fixture:`).
- **Review trailers.** `Review-Accepted: <n>` and `Review-Rejected: <n>` (non-negative integers, 0 allowed) in the
  message's last paragraph, the trailer block that also holds `Co-Authored-By`. Git does not read trailers anywhere
  else.
- **A task** is a top-level checkbox line of `tasks.md` whose text starts with a bold label: `- [x] **T3** — …`,
  `- [ ] **T1b** — …`, `- [x] **Review** — …`. Indented checkboxes are sub-items, not tasks.
- **A spec is done** when its `tasks.md` lists at least one task and every one is ticked. Its **done commit** is the
  first commit of the last unbroken run of commits after which every task in `tasks.md` is ticked: the commit that
  ticked the last task, not a later edit.
- **Lead time** of a done spec is the hours, to one decimal, from the oldest commit touching `specs/NNN-*/` (under
  any slug, so a renamed folder keeps its history) to its done commit. A spec written and finished in one commit
  shows "same commit"; under an hour shows minutes.

## Acceptance criteria
Each criterion maps to at least one test (named in `tasks.md`). No criterion needs an API key or a network
connection: GitHub is faked with `respx`, the database is the test Postgres.

- **AC1 (delivery per spec)**: Given a git repository with `specs/NNN-*/` folders at `HEAD`, when the metrics are
  computed, then every folder but `000-template` reports:
  - its status, from the line of `requirements.md` that starts with `**Status:**` (a criterion quoting the marker in
    prose does not count);
  - its tasks done and total;
  - its lead time from the whole history, or none when it is not done;
  - its commits and review-fix commits within the window only.

  A done spec whose status is not `implemented` is flagged "tasks done, status not set"; a spec that is not done is
  in progress and has no lead time.
- **AC2 (weekly activity)**: Given commits over several ISO weeks, when the metrics are computed, then each week of
  the window that has commits reports:
  - its commits;
  - the share co-authored by an agent: a `Co-Authored-By` value containing one of the patterns, case-insensitive
    (default `claude`, `copilot`, `codex`, `cursor`; `--ai-pattern` replaces them and can be repeated);
  - lines added in test files against lines added in other code files.

  Code files are `.py`, `.ts`, `.tsx`, `.sql` and `.tf`; a code file is a test file when it is under `tests/` or
  `web/e2e/`, or its name is `test_*.py`, `*_test.py`, `*.test.ts(x)`, `*.spec.ts(x)` or `*.e2e.ts(x)`. Merge commits
  are not counted. A commit made at 01:30+02:00 on a Monday is 23:30 UTC on Sunday: it belongs to the
  week and the day that end then, with any `TZ`.
- **AC3 (review findings)**: Given review-fix commits, when the metrics are computed, then per spec and in total:
  - accepted and rejected findings are summed over the review-fix commits that carry both trailers;
  - a spec with no review-fix commit in the window shows "no review fix";
  - a spec none of whose review-fix commits carries both trailers shows "not recorded", never zero;
  - a spec where only some do shows the sums and "k of n fixes recorded".
- **AC4 (pull requests, optional)**:
  - Given no `--github`, when the command runs, then it makes no request to GitHub, even with `GITHUB_TOKEN` set.
  - Given `--github owner/repo`, the command uses that repository. Given a bare `--github`, it takes the repository
    from `git remote get-url origin` when that is a `github.com` URL (`https` or `ssh`); otherwise, or with no origin,
    the section says so without a request.
  - Given `--github` without `GITHUB_TOKEN`, then no request is made and the section says why.
  - Given `--github` and a `GITHUB_TOKEN`, when the command runs, then for pull requests merged in the window (by
    `mergedAt`, in UTC; with no `--since`, from the UTC date of the first commit) the report gives:
    - their count;
    - lead time p50 and p90 in hours, from the first commit's committer date to the merge (linear interpolation);
    - the share with a review, a comment or a review thread started by an AI reviewer login (`--ai-login`,
      repeatable, default `claude`; logins are compared without a `[bot]` suffix and case-insensitively on both
      sides, because GraphQL names a bot `claude` and REST `claude[bot]`);
    - the AI reviewer's threads addressed (resolved or outdated) against those left open.
  - Pages are fetched until the search is exhausted. When the search has more results than GitHub returns (1000),
    or a pull request has more reviews, comments or threads than one request reads, the section says how many were
    cut short, so no number silently undercounts.
  - Given GitHub answers 401, 403, another error status, a rate limit or a GraphQL error, or cannot be reached, then
    the section names which, and the rest of the report is still written.
  - In every case, the token appears in neither the report, the JSON nor the logs.
- **AC5 (eval trend)**: Given results in `EVAL_RESULTS_DIR` (default `evals/results/`) and the baselines in
  `evals/baseline/`, when the metrics are computed, then one row per baseline (by file name: `golden` and
  `golden-smoke` are separate rows) and check reports:
  - the results the gate would compare with that baseline (`evals.gate.matches`: its kind and filters, no
    `meta.private` run), created before the end of the window, ordered by `created_at`;
  - how many gave a number for the check and how many did not (missing);
  - the first number, and the newest result's value ("missing" when it has none);
  - the best and worst of the numbers (for a `min` check the highest is best, for a `max` check the lowest);
  - whether the newest result meets the check, by `evals.gate.check`, the function the gate runs (a newest result
    without the value fails it).

  A baseline with no result shows "no result" and no numbers.
- **AC6 (LLM cost, optional)**:
  - Given no `--from-db`, the command does not read Postgres. Given `--from-db`, it reads `DATABASE_URL`. Given
    `--from-db` without `DATABASE_URL`, or a database that cannot be read, the section says which, the command does
    not fall back to a default address, and the rest of the report is still written.
  - Given runs created in the window, the report gives per ISO week the runs, total `cost_usd` and mean per run, over
    every run whatever its status.
  - It gives per finished run (status in `FINISHED_STATUSES` of `scripts/cost_model.py`: `done`, `rejected`,
    `stopped`, `awaiting_approval`, `awaiting_triage`) and per pair of model profile and mode: the runs, p50 and p95
    of `cost_usd`. A run that named no profile is labelled "server default (not recorded)": it ran on whatever
    `MODEL_PROFILE` the server had. Runs with model overrides form rows of their own.
  - Beside each named profile, the cost model's estimate per run for that mode: `scripts/cost_model.py` priced on
    the latest golden result in the same results directory for full runs, or the priors otherwise, and on the priors
    for quick runs. The source of the usage and its caveat (a `local`-profile result) are named in the report. Runs
    with no profile, with overrides, or on a profile no longer in `config/models.yaml` get no estimate.
  - Neither `DATABASE_URL` nor its password appears in the report, the JSON or the logs.
- **AC7 (command and report)**:
  - `uv run python scripts/sdlc_metrics.py [--since] [--until] [--github [owner/repo]] [--ai-login]... [--ai-pattern]...
    [--from-db] [--json] [--write] [--generated-at] [--repo]`.
  - Given `--write`, when the command runs, then `docs/reports/sdlc-metrics.md` is replaced whole and states when it
    was generated, the window, which part of the window each section uses, and every source, used or unavailable,
    with the reason.
  - Given `--json`, then the same data is printed as JSON and the command exits 0.
  - Given the same commit, results, database and arguments, with `--generated-at`, then the output is
    byte-identical on any day and in any time zone.
  - Given a shallow clone, then the history sections are marked partial.
  - Given an optional source that is missing, the command exits 0; given a bad argument (an unparseable date or
    time, `--since` after `--until`), it exits 2.
- **AC8 (way of working)**:
  - Given `docs/agentic-sdlc.md`, when the document test runs, then it has the sections "The loop" (constitution to
    CHANGELOG), "Roles" (the roles of §13.3, each with its skills, subagents, commands, hooks and workflows),
    "Conventions" (the commit subjects and trailers the metrics read, and where trailers must go) and "Measuring"
    (what each number means and what it cannot say).
  - Given `docs/ai-engineering-standards.md`, when the document test runs, then it has the sections "Accepting agent
    output", "Paths that always need a human", "Prompts and LLM tasks", "Review findings" and "Hardening
    checklists", and every critical path it lists exists.
  - Given either document, when the document test runs, then every reference (a test, code, a setting, a document,
    a command, a route, a directory) resolves, and no command, route or shell block is left outside a checked
    reference.
- **AC9 (presales)**:
  - Given `docs/presales/discovery-template.md`, when the document test runs, then it has one section per area:
    process, data, integrations, legal limits (including data residency and the Azure tenant option), success
    metrics and the token budget, and each question says why it matters for the design.
  - Given `docs/presales/workshop-agenda.md`, then its timed table's `Minutes` column adds up to 120.
  - Given `docs/presales/demo-script.md`, then it has the seven steps of §19 in a table whose `Minutes` column adds
    up to 10–12, and each step has what to show, what to say, the command or page that shows it, and a fallback when
    a dependency (an API key, Langfuse) is missing.
  - Given any of them, every command, path, route and page they name resolves, under the same rule as AC8.
- **AC10 (blueprints)**: Given `docs/blueprints/`, when the document test runs, then `README.md` links every
  blueprint in the folder, each blueprint has the sections Problem, Shape, In this repository, Reuse, Tests and
  Pitfalls, and its references resolve.
- **AC11 (conventions)**:
  - Given `specs/000-template/tasks.md`, then it lists a review task (a `**T<n>**` line) that asks for the review
    trailers.
  - Given `docs/constitution.md`, when `scripts/gen_agent_rules.py` renders the agent rules, then `CLAUDE.md`,
    `AGENTS.md` and `.github/copilot-instructions.md` carry the metrics command, and the generator's check passes.

## Out of scope
- Langfuse as a data source. Postgres holds the same `llm_called` costs; Langfuse can be self-hosted or absent, and
  one fewer credential keeps the report reproducible. Recorded in ADR 0020.
- The cost of the development agents themselves (Claude Code or Copilot spend per spec). It is not in the
  repository. The report says so and names where it lives (the provider's usage export).
- Lines written by an agent rather than a person. The `Co-Authored-By` trailer marks a commit as agent-assisted; it
  cannot apportion lines, and the report says so.
- Backfilling review trailers into past commits: history is not rewritten. Earlier review fixes show "not recorded".
- An automatic PR description with eval and cost deltas (§13.4): the eval gate already writes its table to the job
  summary.
- Slides. The demo runs on the product itself; the architecture diagram is the one in `README.md#architecture`.

## Constitution check
- [x] LLM calls only through `agentkit.llm` with a named task: none. The metrics are computed, not generated.
- [x] Data and network access only through MCP tools: no agent or graph node is involved. This is developer tooling
  run from the command line, like `scripts/cost_model.py`; its one outbound call (GitHub) happens only on request.
- [x] `agentkit/` imports no application code: `agentkit.sdlc` reads git and GitHub only; the app-specific inputs
  (eval results, run costs) are read by `scripts/sdlc_metrics.py`.
- [x] Provenance (`chunk_id`) for every fact: not applicable (no profile facts). Every number in the report names
  its source.
- [x] Untrusted input isolated; no write tools for writer/reviewer: unchanged. The report never contains offer or
  run text, only counts and costs.
- [x] Secrets only in the environment: `GITHUB_TOKEN` and `DATABASE_URL` are read from the environment and never
  printed (AC4, AC6).
- [x] Testable without API keys: a temporary git repository, `respx` for GitHub and the test Postgres.
- [x] Architecture decision recorded: ADR 0020 (a new `agentkit` subpackage and an optional outbound integration).
- [x] Evals: no prompt, model, graph or retrieval change; no eval run needed. `evals/gate.py` is refactored
  (`matches` extracted), and its existing tests cover it.
