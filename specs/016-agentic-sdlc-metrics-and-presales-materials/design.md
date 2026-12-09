# 016 — Agentic SDLC metrics and presales materials: design

## Context
docs/spec.md §13 describes the agentic SDLC. Stage 1 delivered most of it:
- `docs/constitution.md` and the generated `CLAUDE.md`, `AGENTS.md` and `.github/copilot-instructions.md`;
- `specs/NNN-*/` with requirements, design and tasks, and ADRs;
- the skills, subagents, commands and hooks in `.claude/`;
- the AI review in CI (`.github/workflows/ai-review.yml`, claude-code-action) and the eval gate
  (`.github/workflows/eval-gate.yml`).

The commit history follows a convention: a subject ending `— spec NNN Tn`, and a `Co-Authored-By` trailer when an
agent took part. The data for §13.6 already exists:
- the history itself;
- the eval results in `evals/results/` with the gate's baselines in `evals/baseline/`;
- the cost of every run in `runs.cost_usd` (which `app/services/metrics.py` reads), and the token counts of its
  `llm_called` events, from which `scripts/cost_model.py` estimates a run's cost per profile.

What is missing is the script that turns these into a report, the two process documents (§13.3 and §13.5), the
presales material (§19) and the blueprints (§2, "reusable blueprints"). §13.6 named Langfuse as a source; ADR 0020
replaces it with Postgres and updates §13.6 and §15.

## Approach

```mermaid
flowchart LR
  git[git log + specs/] --> core[agentkit.sdlc]
  gh[GitHub GraphQL, only with --github] --> core
  ev[evals/results + baselines] --> script[scripts/sdlc_metrics.py]
  db[(runs, only with --from-db)] --> script
  cm[scripts/cost_model.py] --> script
  core --> script
  script --> md[docs/reports/sdlc-metrics.md]
  script --> json[--json]
```

**The reusable part is `agentkit/sdlc/`.** It depends on nothing in the app, is typed strictly, and is a blueprint
in its own right: any repository with specs folders and commit trailers can use it.

- `git.py`:
  - `window(since, until) -> tuple[datetime | None, datetime]`: the half-open UTC interval of requirements.md
    "Definitions".
  - `read_commits(repo, since, until) -> list[Commit]` runs one `git log` with a fixed format (record and unit
    separators, `%x1e` and `%x1f`) and `--numstat --no-renames`. It parses the subject, the trailers
    (`%(trailers:only,unfold)`), merge status and the lines added and deleted per file. `Commit.committed` is the
    committer date in UTC. Git narrows the log with `--since=@<epoch>` and `--until=@<epoch>` (Unix seconds, so no
    local time zone takes part); the exact window is then applied in Python. The result is ordered by commit date.
  - `is_shallow(repo) -> bool` (`git rev-parse --is-shallow-repository`): a shallow clone's history is incomplete,
    and the report says so.
  - No shell is involved: `subprocess.run([...])` with a list of arguments, and `--no-pager`.
- `specs.py`: `spec_progress(repo, commits, specs_dir="specs") -> list[SpecProgress]` reads each `specs/NNN-*/` of
  `HEAD` (`git ls-tree`), but `000`:
  - the status, from the line of `requirements.md` that starts with `**Status:**`;
  - tasks done and total, from top-level `- [x]` and `- [ ]` lines whose text starts with a bold label;
  - the first commit touching the spec, under any slug: `git log -- ':(glob)specs/NNN-*/**'`;
  - the done commit: `git log --reverse --name-only -- ':(glob)specs/NNN-*/tasks.md'` lists the file's versions
    (with the path each commit had), one `git cat-file --batch` reads them all, and the done commit is the first of
    the final run of versions with every task ticked;
  - the commits naming `spec NNN` and the review-fix commits among them (requirements.md "Definitions":
    `^fix(\(…\))?!?:` and the word `review`);
  - per review-fix commit, both review trailers or neither: `review_recorded` counts those with both, and the sums
    run over them only. `review_accepted` and `review_rejected` are `None` when none recorded them.

  Files are read from `HEAD` with `git cat-file`, never the working tree: the report is a function of the commit.
- `activity.py`: `weekly(commits, ai_patterns, test_prefixes) -> list[Week]`:
  - commits per ISO week of the UTC committer date;
  - the agent-assisted share (a `Co-Authored-By` value containing a pattern, case-insensitive);
  - lines added in test files against other code files, with the classification of AC2: code suffixes
    `CODE_SUFFIXES`, test prefixes `TEST_PREFIXES` (`tests/`, `web/e2e/`) or a test file name;
  - merges skipped.
- `github.py`: `pull_requests(slug, token, since, until, ai_logins, client) -> PrSummary | Unavailable`.
  - `token: str | None`. With none, it returns `Unavailable("GITHUB_TOKEN is not set")` before any request.
  - `since` is a date: with no `--since`, the script passes the UTC date of the first commit in the window.
  - One GraphQL `search(type: ISSUE)` query, `repo:<slug> is:pr is:merged merged:<since>T00:00:00+00:00..<until>T23:59:59+00:00`,
    paged by cursor 50 at a time (`first` is a GraphQL variable, not formatted into the query) until `hasNextPage`
    is false. The search returns at most 1000 results: when `issueCount` is larger, `PrSummary.capped` holds the
    number not read.
  - Per pull request: `mergedAt`, the first commit's `committedDate`, `reviews(first: 50)`, `comments(first: 50)`
    and `reviewThreads(first: 100)` with `totalCount`, and per thread `isResolved`, `isOutdated` and the first
    comment's author. A pull request where any `totalCount` exceeds what was read counts in `PrSummary.truncated`.
  - `mergedAt` is checked against the window again in Python, so a time-zone reading of the search cannot widen it.
  - Logins are compared without `[bot]` and lower-cased, on both sides.
  - An HTTP status other than 200, a `RATE_LIMITED` error, another GraphQL error or a transport error returns
    `Unavailable(reason)`. The reason holds the status or the error type only, never the response body or the token.
  - `httpx.AsyncClient` is injected, so tests use `respx`.
- `report.py`: `SdlcReport` (a dataclass holding every section, and a source list of `Source(name, used, detail)`),
  `SdlcReport.to_dict()` for `--json`, and `render_markdown(report) -> str`.
  - Tables are deterministic: sorted, numbers rounded.
  - An unavailable section renders its reason.
  - Eval trend and cost rows are plain dataclasses (`TrendRow`, `CostWeek`, `ProfileRunCost`), so the renderer does
    not know where they came from. (`ProfileRunCost`, not `ProfileCost`: `scripts/cost_model.py` has a
    `ProfileCost` already.)
  - Each section states the part of the window it uses: Specs (status, tasks and lead time from the whole history;
    commits and review fixes in the window), Weeks, Pull requests, Eval trend (results created before the window
    ends) and LLM cost (runs created in the window).

**The app-specific part is `scripts/sdlc_metrics.py`.**
- Eval trend: `eval_trend(results_dir, baselines_dir, until) -> list[TrendRow]`.
  - `evals/gate.py` gains `matches(result, baseline) -> bool` (kind, `where` filters, not `meta.private`), which its
    own `newest` then uses, so the gate and the trend cannot choose results differently. The pass/fail of the newest
    result is `gate.check(baseline, newest)`, unchanged.
  - Results are read from `results_dir` (`EVAL_RESULTS_DIR` or `evals/results/`), those created at or after the end
    of the window dropped, then ordered by `created_at`.
  - Per baseline file and check: `n` the results with a number for the metric, `missing` those without, `first` the
    oldest number, `latest` the newest result's value (`None`, shown "missing", when it has none), `best` and
    `worst` over the numbers (for `min` checks best is the maximum, for `max` checks the minimum), and `latest_ok`
    from `gate.check` on that same newest result. A baseline without results gives one row per check with `n = 0`
    and no numbers.
- Cost (`--from-db`): `DATABASE_URL` from the environment only, as `scripts/cost_model.py` does. Without it, the
  section is unavailable; `app.config.Settings` and its default address are not used. Two read-only queries on
  `runs`, each restricted to `created_at` in the window (bound as `timestamptz`, so the session's time zone plays no
  part):
  - per week: `to_char(date_trunc('week', created_at AT TIME ZONE 'UTC'), 'IYYY-"W"IW')`, with `count(*)`,
    `sum(cost_usd)` and `avg(cost_usd)` over every run;
  - per finished run: `status = ANY(FINISHED_STATUSES)`, `GROUP BY model_profile, mode, model_overrides <>
    '{}'::jsonb`, with `count(*)` and `percentile_cont(0.5)` and `percentile_cont(0.95) WITHIN GROUP (ORDER BY
    cost_usd)`.

  `FINISHED_STATUSES` becomes a constant of `scripts/cost_model.py`, used by `usage_from_db` and by this query, so
  the two cannot drift.

  The estimate per run: `cfg = load_models_config(ROOT / "config" / "models.yaml")`. For full runs,
  `path, note = latest_golden(results_dir)`, and the usage is `usage_from_evals(path)`, or `usage_from_priors("full")`
  when there is no path or it recorded no usage. For quick runs, `usage_from_priors("quick")`. Then
  `build_report(usage, cfg).profiles` gives `ProfileCost.per_run` per profile name (`default` for none). The cost
  section's `Source` names the usage (the result file or the priors) and the note. A run with no profile, with
  overrides, or on a profile `build_report` does not price (no longer in the config) gets no estimate. A connection
  or query error makes the section unavailable with the error type only: the address holds a password, and neither
  it nor `DATABASE_URL` is ever printed.
- GitHub: only with `--github`. `--github owner/repo` names the repository; a bare `--github` takes the slug from
  `git remote get-url origin` when it is a `github.com` URL (`https` or `ssh`), and otherwise the section is
  unavailable. The token comes from `GITHUB_TOKEN`.
- Output:
  - Markdown on stdout.
  - `--json` gives `SdlcReport.to_dict()`.
  - `--write` replaces `docs/reports/sdlc-metrics.md` whole (the report is entirely generated, with a header saying
    so).
  - `--until` defaults to the UTC date of `--generated-at` when that is given, otherwise today (UTC); `--since` to
    none (the first commit). So `--generated-at` alone pins the whole output.
  - `--repo` (default: this repository) measures another checkout; tests use it with a temporary repository, and
    replace the module's `REPORT` path for `--write`.
  - A shallow clone marks the git source and the history sections partial.
  - `--ai-pattern` (repeatable) replaces `AI_PATTERNS`; `--ai-login` (repeatable) defaults to `claude`.
  - The generation time is the only non-deterministic value; `--generated-at` pins it.
  - Exit 2 on a bad argument (argparse, and `--since` after `--until`); 0 otherwise.

**Conventions (AC11).**
- Every review-fix commit carries `Review-Accepted: <n>` and `Review-Rejected: <n>`, 0 included, in the trailer
  block with `Co-Authored-By`. A rejected finding is one that was checked and judged wrong or not worth changing; the
  commit body says why.
- `specs/000-template/tasks.md` gains a review task line asking for them, and `docs/agentic-sdlc.md` explains them.
- `docs/constitution.md` gains the command, and `scripts/gen_agent_rules.py` regenerates `CLAUDE.md`, `AGENTS.md` and
  the Copilot instructions.

**Documents.**
- `docs/agentic-sdlc.md`, with the sections of AC8:
  - "The loop": constitution, spec, spec review, tasks, implementation with hooks, reviewers, evals, CHANGELOG;
  - "Roles": the roles of §13.3, each with its skills, subagents, commands, hooks and workflows;
  - "Conventions": subjects, trailers and where trailers must go;
  - "Measuring": what each number means and what it cannot say (a trailer marks assistance, not authorship; lead
    time includes waiting).
- `docs/ai-engineering-standards.md`, with the sections of AC8:
  - "Accepting agent output": allowed when tests cover the change, the diff is small and no critical path is touched;
  - "Paths that always need a human": the model layer, guardrails, auth, MCP write tools, prompts, migrations,
    deploy and CI, as a list of `dir:` and `code:` references the doc test resolves;
  - "Prompts and LLM tasks", "Review findings" and "Hardening checklists" (links to `docs/security/owasp-llm.md` and
    the security reviewer).
- `docs/presales/`:
  - The discovery template: one section per area of AC9, with question tables giving why each question matters.
  - The workshop agenda: a timed table with a `Minutes` column that adds up to 120.
  - The demo script: seven steps in a table with a `Minutes` column adding up to 10–12, then a section per step with
    "Show", "Say", the command or page, and a fallback. Step 1 uses the architecture diagram in
    `README.md#architecture`. With no API key, the run uses `MODEL_PROFILE=local` (Ollama) or the recorded golden
    results. With no Langfuse, the run's own cost and timeline in the UI and `GET /metrics/summary` stand in.
- `docs/blueprints/`: a README linking every blueprint, and four blueprints:
  1. the provider-agnostic model layer (`agentkit.llm`);
  2. data access only through MCP (`agentkit.mcp`, `mcp_servers/`);
  3. the eval gate in CI (`evals/`, `.github/workflows/eval-gate.yml`);
  4. the agentic SDLC kit (`.claude/`, `specs/000-template`, the constitution generator, `agentkit.sdlc`).

  Each has the sections Problem, Shape, In this repository, Reuse, Tests and Pitfalls. Pitfalls are taken from
  `docs/DECISIONS.md`, with numbers.

**References in the documents.** `tests/unit/doc_refs.py` gains three kinds, with cases in
`tests/unit/test_doc_refs.py`:
- `cmd: <command>`, one shell command, optionally after `cd web &&`:
  - `uv run python <script.py> [args]`: the script exists and declares every `--flag` given; positional arguments
    are free. `uv run python -m <module> [args]`: the module is importable.
  - `uv run <pytest|ruff|mypy|uvicorn> …`: paths given to it exist; uvicorn's `module:app` is defined.
  - `make <target>`: a target of the Makefile.
  - `docker compose [-f <file>] [--profile <p>]… <verb> [flags] [service…]`: the file (default
    `docker-compose.yml`) exists, and each profile and service is in it.
  - `pnpm <script>` (in `web/`): a script of `web/package.json`.
  - `git …` and `gh …`: accepted without a check; they are the tools', not the repository's.
  - Anything else is unresolved.
- `route: <METHOD> /path`: a path and method of the API's OpenAPI document, `web/openapi.json` (kept current by
  `scripts/export_openapi.py --check`), path parameters matched by position (`/runs/{id}` matches `/runs/{run_id}`). `route: /path`: a page of the web UI, `web/src/app/<path>/page.tsx`, ignoring route groups
  (`(x)`) and matching `[param]` segments by position.
- `dir: <path>`: a directory in the repository.

The document tests of specs/016 also refuse what would escape the check: an inline code span that starts like a
command (`uv `, `make `, `docker `, `pnpm `, `cd `, `git `, `gh `, `curl `) or a route (`GET /`, `POST /`…), and a
`bash`/`sh` fenced block, unless every line of the block resolves as a `cmd:` (comments and blank lines aside).

`tests/unit/test_sdlc_docs.py`, the test of these documents, joins `SELF`: it cannot be cited as proof.

## Interfaces
- Python, all in `agentkit.sdlc`:
  - `window(since: date | None, until: date) -> tuple[datetime | None, datetime]`
  - `read_commits(repo: Path, since: date | None, until: date | None) -> list[Commit]`
  - `is_shallow(repo: Path) -> bool`
  - `spec_progress(repo: Path, commits: list[Commit], specs_dir: str = "specs") -> list[SpecProgress]`
  - `weekly(commits: list[Commit], ai_patterns: tuple[str, ...], test_prefixes: tuple[str, ...]) -> list[Week]`
  - `async pull_requests(slug: str, token: str | None, since: date, until: date, ai_logins: tuple[str, ...],
    client: httpx.AsyncClient) -> PrSummary | Unavailable`
  - `render_markdown(report: SdlcReport) -> str`
- `evals/gate.py`: `matches(result: dict, baseline: dict) -> bool` (new; `newest` uses it).
- `scripts/cost_model.py`: `FINISHED_STATUSES` (new constant; `usage_from_db` uses it).
- `scripts/sdlc_metrics.py`: `eval_trend(results_dir: Path, baselines_dir: Path, until: date) -> list[TrendRow]`,
  `async cost(conninfo: str, since: date | None, until: date, results_dir: Path) -> Cost`,
  `estimates(results_dir: Path) -> tuple[dict[str, dict[str, float]], str]`, `main(argv) -> int`.
- CLI: `uv run python scripts/sdlc_metrics.py`, with these options:
  - `--since YYYY-MM-DD` and `--until YYYY-MM-DD`;
  - `--github [owner/repo]`, `--ai-login <login>` (repeatable; default `claude`) and `--ai-pattern <text>`
    (repeatable; default `claude`, `copilot`, `codex`, `cursor`);
  - `--from-db`;
  - `--json` and `--write`;
  - `--generated-at` (ISO 8601);
  - `--repo <path>` (default: this repository).
- HTTP (outbound, only with `--github`): `POST https://api.github.com/graphql` with
  `Authorization: Bearer $GITHUB_TOKEN`.

## Data
- No migration. Read-only queries on `runs`.
- No new setting in `app.config`: `GITHUB_TOKEN` and `DATABASE_URL` are read by the script from the environment,
  like `scripts/cost_model.py` does.
- New files:
  - `docs/reports/sdlc-metrics.md` (generated, committed);
  - `docs/agentic-sdlc.md` and `docs/ai-engineering-standards.md`;
  - `docs/presales/{discovery-template,workshop-agenda,demo-script}.md`;
  - `docs/blueprints/{README,model-layer,mcp-only-data-access,eval-gate,agentic-sdlc-kit}.md`;
  - `docs/adr/0020-sdlc-metrics-from-the-repository.md`.

## Alternatives considered
| Option | Why not |
|---|---|
| Langfuse API for cost | Same numbers as Postgres (`llm_called` is mirrored); needs keys and a running Langfuse; Postgres is the system of record |
| GitHub REST instead of GraphQL | Review-thread resolution (`isResolved`) exists only in GraphQL; REST would need one call per PR per resource |
| Review findings counted from CHANGELOG "After review" bullets | Prose, counts fixes only, no rejections; trailers are machine-readable and cost one line per commit |
| `git notes` to backfill review counts into old commits | Notes are not pushed or fetched by default and are easy to lose; "not recorded" is honest |
| Lead time ending at the commit that set `**Status:** implemented` | Four specs (007–010) were finished without the status line; setting it now would record a day for work of minutes. The commit that ticked the last task is when the work was done |
| The whole thing in `scripts/` | Scripts are outside mypy strict and not reusable; the generic part belongs to the SDK package |
| A dashboard page in the web UI | The audience is a team lead and a client, reading a committed report or a PR artefact; `/metrics/summary` already serves operations |

## Risks and mitigations
- **The metrics are read as productivity claims.** The report states what each number cannot say: a co-author
  trailer marks assistance, not authorship; lead time includes waiting; one developer's history is not a team
  baseline. `docs/agentic-sdlc.md` repeats it.
- **Git output parsing breaks on unusual subjects** (a separator character in a message). The record and unit
  separators are control characters, and a test commits a subject with `|`, quotes and Unicode.
- **Time zones shift a commit between days or weeks.** Every date is converted to UTC, git is given Unix seconds,
  and a test runs with `TZ=Asia/Tokyo` on a commit made at 01:30+02:00 on a Monday (Sunday in UTC). The cost test
  runs its Postgres session in `Asia/Tokyo` (`PGTZ`).
- **A shallow clone undercounts.** CI checks out one commit by default: the report detects
  `--is-shallow-repository` and marks the history sections partial instead of reporting a short history as the
  truth. The tests build their own repositories and do not depend on the checkout.
- **The GitHub token leaks into an error.** The reason holds the status only, and a test asserts the token is in
  neither the report, the JSON nor the logs.
- **A number silently undercounts.** The search cap and per-PR page limits are reported (`capped`, `truncated`),
  and runs on an unrecorded profile or with overrides are kept apart rather than mixed in.
- **The report changes on every run, causing commit noise.** `--write` is run by hand at the end of a stage, not
  in CI. Only the header's timestamp differs for the same inputs.
- **The presales docs drift from the product.** Every command, path, route and page is a checked reference, and the
  minute totals are tested.

## ADRs
ADR 0020: the SDLC metrics come from the repository (git history and trailers, the eval results) and Postgres, with
GitHub optional and Langfuse not used; the generic part lives in `agentkit.sdlc`. Smaller choices (review trailers,
the done commit, the cost grouping) go in `docs/DECISIONS.md`.
