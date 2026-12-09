---
status: accepted
date: 2026-12-09
---

# 0020 — SDLC metrics from the repository and Postgres; GitHub optional, Langfuse not a source

## Context and problem statement
Spec v3 §13.6 asks for `scripts/sdlc_metrics.py`, a report that answers "how do you measure the effect of AI in
delivery?": lead time, AI review share, review findings accepted and rejected, the eval trend, and LLM cost per week
and per profile. The draft named the GitHub API and Langfuse as its sources. Most of the data, though, is already in
the repository (the commit history, its `Co-Authored-By` trailers, the `specs/NNN-*/` folders, the eval results)
and in Postgres (`runs.cost_usd`). The question is which sources the report reads, and where the code that reads
them lives.

## Decision drivers
- reproducible: the same inputs give the same report, so it can be committed and compared over time
- no credential needed for the default report; an optional source fails soft and says why
- the numbers come from the system of record ([ADR 0003](0003-postgres-for-everything.md)), not a copy of it
- review findings are counted from data a machine can read, without rewriting history
- the generic part is reusable by another repository, typed strictly, and does not import the app
  ([ADR 0005](0005-agentkit-standalone.md))

## Considered options
1. **Repository and Postgres first; GitHub optional; generic code in `agentkit.sdlc`.**
   - The commit history gives activity, per-spec lead time and review findings. The findings come from
     `Review-Accepted` and `Review-Rejected` trailers on review-fix commits.
   - The eval results and the gate's baselines give the trend.
   - `runs` in Postgres gives the cost, with `--from-db`.
   - GitHub GraphQL gives pull-request lead time and AI review threads, only with `--github` and a token.
   - `agentkit/sdlc/` reads git and GitHub; `scripts/sdlc_metrics.py` adds the app's results and costs.
2. **GitHub and Langfuse as the sources, as the draft said.**
   - Pull requests, reviews and comments from the GitHub API.
   - Cost per run and per week from the Langfuse API.
   - Everything in one script.
3. **A metrics page in the web UI** fed by the API, next to `/metrics/summary`.

## Decision outcome
Chosen: **option 1**.
- Reproducible: git, the committed results and a database snapshot give identical output with `--generated-at`.
  Langfuse's numbers depend on its retention and sampling, and GitHub's on the token's view.
- No credential for the default report: history and eval results need none. GitHub needs a token and is asked for
  explicitly; Langfuse would need two keys and a running instance, which many deployments of this app do not have
  (a separate compose file, `deploy/observability/langfuse.compose.yml`).
- System of record: `llm_called` events and `runs.cost_usd` are written to Postgres first and mirrored to Langfuse,
  so Langfuse adds no number Postgres lacks.
- Readable findings: trailers cost one line per commit and need no service. GitHub review threads cover only the AI
  review in CI, not the subagent reviews done before a commit.
- Reusable: the git and GitHub parts know nothing of the app and sit in `agentkit`, under mypy strict. The script
  that knows the app's results and tables stays in `scripts/`, like `scripts/cost_model.py`.

Option 2 makes the default report depend on two remote services and three secrets, and loses the per-spec view.
Option 3 serves operators, not a team lead or a client reading a committed report, and `/metrics/summary` already
covers operations.

### Consequences
- Good: the report runs offline on a laptop or in CI (with the full history: a shallow clone is reported as partial),
  and the committed `docs/reports/sdlc-metrics.md` can be compared over time.
- Good: `agentkit.sdlc` is a blueprint in itself: any repository with spec folders and commit trailers can use it.
- Good: every optional source names why it is missing instead of reporting zero.
- Bad: most findings before the trailer convention (it began with spec 015's second review) are "not recorded";
  history is not rewritten to add them.
- Bad: the numbers rely on commit conventions (subjects naming `spec NNN`, trailers in the last paragraph). A commit
  that breaks them is not counted, and the report cannot tell.
- Bad: the cost of the development agents themselves (Claude Code, Copilot) is not in the repository; the report
  points to the provider's usage export.

## Links
- Spec: docs/spec.md §13.6 · Feature spec: specs/016-agentic-sdlc-metrics-and-presales-materials · Code:
  `agentkit/sdlc/`, `scripts/sdlc_metrics.py`
