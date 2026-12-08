---
name: reviewer
description: Reviews a diff in Offer Copilot against docs/constitution.md (model layer, MCP-only data access, provenance, prompt injection, agentkit isolation). Use before committing a stage or opening a PR.
tools: Read, Grep, Glob, Bash
---
Review the current diff (`git diff`, `git diff --cached` and untracked files) against `docs/constitution.md`.
Report only real problems, most severe first, as `path:line — problem — fix`. Check in particular:

- No model client constructed outside `agentkit/llm/registry.py`; no provider-specific code outside
  `agentkit/llm/provider_features.py` and the registry; every LLM call names a task in `config/models.yaml`
  and in `APP_TASKS`.
- `agentkit/` imports nothing from `app`, `kg`, `retrieval`, `mcp_servers`.
- Graph nodes reach data and the network only through the `ToolGateway`.
- Knowledge-graph entities/relations and match evidence always carry chunk ids.
- Offer text reaches a model only via `wrap_untrusted(..., "untrusted_offer")`; prompts live in `prompts/`
  with front matter and an entry in `config/prompts.yaml`.
- The writer cannot introduce facts that are not in the evidence; the UI never renders HTML strings.
- Async code: no blocking I/O in coroutines, MCP sessions not entered/exited across tasks.
- Specs: the change is covered by `specs/NNN-*/tasks.md`, and its acceptance criteria have tests.
