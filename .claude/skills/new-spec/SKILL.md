---
name: new-spec
description: Start a new feature the Spec-Driven way - creates specs/NNN-<slug>/ (requirements, design, tasks) from the template and fills it from the request. Use before writing code for any new feature or behaviour change in Offer Copilot.
---

# New feature specification

1. Read `docs/constitution.md` and the relevant section of `docs/spec.md`.
2. Create the folder: `uv run python scripts/new_spec.py "<Feature title>" --section <spec section>`.
3. Fill `requirements.md`:
   - problem (2–3 sentences), user stories,
   - **acceptance criteria as Given/When/Then**, numbered AC1…; each must be testable without API keys
     (fake provider) unless explicitly marked `live`,
   - out of scope, and tick the constitution checklist honestly (explain any unchecked item).
4. Fill `design.md`: where it sits in the architecture, interfaces (Python/HTTP/MCP/events), data/migrations,
   alternatives considered, risks. Architectural decisions → `write-adr` skill.
5. Fill `tasks.md`: small tasks, each naming the AC it covers and the test that proves it.
6. Ask the `spec-reviewer` subagent to review the spec; fix what it reports.
7. **Stop and ask for acceptance** before implementing (unless the user already approved the spec).
