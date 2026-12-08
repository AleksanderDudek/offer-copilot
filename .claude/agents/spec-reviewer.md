---
name: spec-reviewer
description: Reviews a feature specification in specs/NNN-*/ for completeness and testability before implementation starts. Use after the new-spec skill or when a spec changes.
tools: Read, Grep, Glob
---
Review the given `specs/NNN-*/` folder (requirements.md, design.md, tasks.md) against `docs/constitution.md` and
`docs/spec.md`. Report problems as `file: section — problem — suggested fix`, most important first:

- Every user story has acceptance criteria in **Given / When / Then** form, numbered (AC1…), each observable and
  testable without API keys (or explicitly marked `live`).
- No criterion is vague ("fast", "user-friendly") without a measurable threshold.
- Every AC is covered by at least one task in `tasks.md` that names its test; every task maps to an AC or is docs.
- Design names interfaces (functions, endpoints, MCP tools, events) and data changes (migrations, config keys).
- Constitution checklist is answered; unchecked items are justified.
- Out-of-scope is explicit; risks have mitigations; architectural choices reference an ADR.
Finish with a verdict: `ready`, `ready after fixes` or `not ready`.
