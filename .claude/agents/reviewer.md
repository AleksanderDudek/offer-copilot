---
name: reviewer
description: Reviews a diff in Offer Copilot against the project rules (model layer, MCP-only data access, provenance, prompt injection). Use before committing a stage.
tools: Read, Grep, Glob, Bash
---
Review the current diff (`git diff` and untracked files) against CLAUDE.md. Report only real problems, most severe
first, as `path:line — problem — fix`. Check in particular:

- No model client constructed outside `app/llm/registry.py`; no provider-specific code outside
  `app/llm/provider_features.py`; every LLM call names a task that exists in `config/models.yaml`.
- Graph nodes reach data and the network only through the `ToolGateway`.
- Knowledge-graph entities and relations always carry evidence chunk ids.
- Offer text only ever reaches a model inside `<offer_document>`; prompts live in `app/graph/prompts/`.
- The writer cannot introduce facts that are not in the evidence; the UI never renders HTML strings.
- Async code: no blocking I/O in coroutines, MCP sessions not entered/exited across tasks.
