# NNN — <feature name>: requirements

**Status:** draft | accepted | implemented  ·  **Spec section:** docs/spec.md §<n>  ·  **Owner:** <name>

## Problem
<Who has which problem today, in two or three sentences.>

## User stories
- As a <user>, I want <capability>, so that <benefit>.

## Acceptance criteria
Each criterion maps to at least one test (named in `tasks.md`).

- **AC1** — Given <context>, when <action>, then <observable result>.
- **AC2** — Given …, when …, then ….

## Out of scope
- <What this feature deliberately does not do.>

## Constitution check
- [ ] LLM calls only through `agentkit.llm` with a named task (new task → `config/models.yaml` + prompt + eval)
- [ ] Data and network access only through MCP tools
- [ ] Provenance (`chunk_id`) for every fact the feature produces
- [ ] Untrusted input isolated (`<untrusted_offer>`); no write tools for writer/reviewer
- [ ] Testable without API keys (fake provider)
