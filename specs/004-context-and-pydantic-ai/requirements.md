# 004 — Context budget and the Pydantic AI offer analyst: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §5.3, §5.4, §16 stage 9  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
Prompts carrying evidence grew with the profile: the matcher sent every retrieved chunk, the writer and reviewer
the first 30 in retrieval order, duplicates included, with no notion of how big the prompt was. The offer
analyst used LangChain structured output only, so an extraction that listed skills the offer never mentioned
went straight into matching.

## User stories
- As the maintainer, I want each task's prompt kept within a configured budget, so that cost and latency stay
  predictable as the profile grows.
- As a candidate, I want the requirements extracted from an offer to be the offer's own, so that I am not
  matched against invented skills.
- As a developer, I want to use Pydantic AI agents without giving up the router, fallbacks and cost accounting.

## Acceptance criteria
- **AC1** — Given `context_budget_tokens` for a task, when a node renders evidence, then the evidence fits what
  the fixed prompt parts leave of the budget (never less than 1500 tokens), evidence cited by the match report
  is kept first, duplicates are dropped, and the most relevant items sit at the start and the end.
- **AC2** — Given a traced run, when evidence is selected, then the node span carries `context.evidence.*`
  (tokens, items, dropped, duplicates, budget).
- **AC3** — Given an offer, when skills are extracted that do not appear in its text, then the model is asked to
  correct them once; if it does not, they are dropped. An inverted salary range is fixed.
- **AC4** — Given a `TaskAgent`, when it runs, then it uses the task's candidates with the same fallback rules as
  `get_structured` (retryable errors and exhausted output retries move to the next model; HTTP 400 raises),
  records a `UsageRecord` per model (failed attempts included) and asks for output natively, through a tool or
  in the prompt according to the model's capabilities.
- **AC5** — Given `get_pydantic_ai_model(task)`, when called, then it returns the primary model with the task's
  settings (no `temperature` for models without the capability, effort mapped) wrapped in a `FallbackModel`
  over the fallbacks; the fake provider maps to `FunctionModel` with the same scripted responder.

## Out of scope
- Long-term memory (`user_prefs`); message-history trimming (nodes pass structured results, not histories).

## Constitution check
- [x] LLM calls only through `agentkit.llm` — `TaskAgent` / `get_pydantic_ai_model` live there
- [x] Data and network access only through MCP tools — unchanged
- [x] Provenance — evidence labels still map back to chunk ids; nothing invents chunks
- [x] Untrusted input isolated — the offer still goes in `<untrusted_offer>`; the validator reads it as data
- [x] Testable without API keys — `FunctionModel` over the fake provider
