# AI engineering standards

The team's rules for working with coding agents in this repository: when their output may be accepted without a
line-by-line review, which paths always need a person, how prompts and LLM tasks change, and how review findings are
handled. The agents' own rules are `doc: docs/constitution.md`; the way of working and its measurements are
`doc: docs/agentic-sdlc.md`. Spec: docs/spec.md §13.5.

## Accepting agent output

Agent output may be accepted without reading every line ("accept all") only when all four hold:

1. **Tests cover it.** The change adds or changes a test that fails without it, and the whole suite is green
   (`cmd: uv run pytest -q`), with lint and types (`cmd: uv run ruff check . && uv run ruff format --check .`,
   `cmd: uv run mypy agentkit app kg retrieval mcp_servers`).
2. **The diff is small.** About 200 changed lines or fewer, in one task of one spec. A larger change is split, or
   read.
3. **No path of the next section is touched.**
4. **It follows an accepted spec.** The task is in a `tasks.md` whose spec was reviewed; the agent did not invent the
   requirement.

Otherwise a person reads the diff. Reading means understanding why each line is there, not checking that it
compiles. The `reviewer` subagent (`doc: .claude/agents/reviewer.md`) is a second reader, never the only one on the
paths below.

## Paths that always need a human

A change under any of these is read by a person, whatever its size, and goes through the `security-reviewer`
subagent (`doc: .claude/agents/security-reviewer.md`) before its commit.

- **The model layer**: `dir: agentkit/llm` and `code: config/models.yaml`. Every model call names a task, and only
  `code: agentkit/llm/provider_features.py` and `code: agentkit/llm/registry.py` know a provider.
- **Guardrails**: `dir: app/guardrails` and `code: config/guardrails.yaml` (prompt injection, PII).
- **Untrusted input isolation**: `dir: agentkit/context` (the `<untrusted_offer>` wrapper and the context budget).
- **Authentication and request limits**: `code: app/api/auth.py`, `code: app/api/ratelimit.py`,
  `code: app/api/bodylimit.py` and `code: app/api/headers.py`.
- **MCP tools that write**: `dir: mcp_servers/tracker` and `dir: mcp_servers/legacy_ats`, and the gateway agents
  reach them through, `dir: agentkit/mcp`.
- **The human approval step**: `dir: app/graph` (writer and reviewer get no write tool; the tracker is written only
  after a person decides).
- **Prompts**: `dir: prompts` and `code: config/prompts.yaml`.
- **Database migrations**: `dir: db/migrations`.
- **Deployment**: `dir: deploy`, `code: Dockerfile` and `code: docker-compose.yml`.
- **CI**: `dir: .github/workflows` and the hooks in `dir: .claude/hooks`.

## Prompts and LLM tasks

- **A prompt is versioned code.** It lives in `prompts/<name>/<version>.md` with front matter, never in Python. A
  change is a new version file; `code: config/prompts.yaml` picks the active one. The version reaches every usage
  record and trace (`test: tests/unit/test_prompts.py::test_capture_records_versions`).
- **A new LLM call is a new task.** Add it with the `add-llm-task` skill (`dir: .claude/skills/add-llm-task`): a task
  in `code: config/models.yaml`, a prompt, a call through `agentkit.llm` (`get_structured`, `get_text`,
  `TaskAgent`), a fake-model test, and a case in the evals. No model client is built by hand.
- **Changes to prompts, models, the graph or retrieval run the evals** before the commit: the `run-evals` skill
  (`dir: .claude/skills/run-evals`), then `cmd: uv run python evals/gate.py`. The eval gate runs again on the pull
  request (`code: .github/workflows/eval-gate.yml`). A baseline moves only for an intended improvement, with its
  numbers in the commit (`cmd: uv run python evals/gate.py --update`).
- **Paid evals are asked for.** The free checks (`cmd: uv run python evals/rag_ablation.py`,
  `cmd: uv run python evals/injection_eval.py --mode heuristics`) run any time; a golden run with a cloud model
  states its budget (`cmd: uv run python evals/run_evals.py --max-cost 0.50 --profile cheap`).

## Review findings

- Every stage ends with the `reviewer` and `security-reviewer` subagents on its diff; a pull request gets the AI
  review in CI as well (`code: .github/workflows/ai-review.yml`).
- Each finding is checked, not obeyed: reproduce it or read the code it names. Fix what holds; reject what does not,
  and say why in the commit body.
- The fixes for one round go in one review-fix commit (`fix: … — spec NNN review`) whose last paragraph carries
  `Review-Accepted: <n>` and `Review-Rejected: <n>` with `Co-Authored-By`, 0 included. The metrics count them
  (`test: tests/unit/test_sdlc_specs.py::test_review_trailers_are_summed_per_spec`); a missing pair is reported as
  "not recorded".
- A finding that changes a decision updates the ADR or `doc: docs/DECISIONS.md` in the same commit.

## Hardening checklists

Before a change on a critical path is committed:

- [ ] **Secrets**: none in code, logs, prompts, events or test fixtures; read from the environment only. The commit
  hook scans for them (`test: tests/unit/test_agentic_sdlc.py::test_secret_scan_blocks_keys_and_env_files`).
- [ ] **Untrusted text**: offer text reaches a prompt only inside `<untrusted_offer>`
  (`code: agentkit/context/isolation.py::wrap_untrusted`); model-written text derived from it is escaped where it
  is quoted in a later prompt (`code: agentkit/context/isolation.py::escape_tags`), not wrapped; and the UI renders neither as HTML. The OWASP LLM mapping lists the mechanisms and their tests:
  `doc: docs/security/owasp-llm.md`.
- [ ] **Tools**: an agent reaches data and the network only through MCP tools; a new write tool needs a human
  decision before it runs and an audit entry after.
- [ ] **Personal data**: pseudonymised before a provider outside the `local` and `azure` profiles; retention as in
  `doc: docs/governance/data-retention.md`.
- [ ] **Workflows**: explicit token permissions, actions pinned to a commit, no event text in a shell command
  (`test: tests/unit/test_workflows.py::test_no_input_or_event_text_is_spliced_into_a_shell_command`).
- [ ] **Deployment**: no stored cloud credential; images scanned before they are pushed
  (`test: tests/unit/test_workflows.py::test_deploy_holds_no_stored_credential_and_only_staging_gets_an_oidc_token`).
- [ ] **Risk register**: a new risk, or a changed one, is in `doc: docs/governance/risk-register.md`.
