---
description: Review the current branch against main with the project reviewers (constitution, security, tests)
---
Review the current branch against `main`:

1. `git diff main...HEAD --stat` to see the scope; list the feature specs it touches.
2. Run the `reviewer` subagent (constitution) and, if the diff touches guardrails, prompts, MCP tools, API auth,
   uploads or `deploy/`, the `security-reviewer` subagent.
3. Check that every changed behaviour has a test and that `specs/*/tasks.md` are ticked accordingly.
4. If `prompts/`, `config/models.yaml`, `config/prompts.yaml`, `app/graph/` or `retrieval/` changed, run
   `/eval-diff`.
5. Output one list of findings, most severe first, `path:line — problem — fix`, and a verdict.
