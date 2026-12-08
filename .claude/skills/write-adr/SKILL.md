---
name: write-adr
description: Record an architectural decision as a MADR in docs/adr/ (next number, index updated). Use when a choice affects structure, dependencies, data, security or interfaces of Offer Copilot.
---

# Write an ADR

1. Check `docs/adr/README.md` - is the decision already recorded (then supersede it instead)?
2. `uv run python scripts/new_spec.py --adr "<Decision title>"` creates `docs/adr/NNNN-<slug>.md` (status: proposed).
3. Fill context, decision drivers, **at least two real options**, the outcome with its justification against the
   drivers, consequences (good and bad), and links to the spec section, feature spec and code.
4. Add the row to the table in `docs/adr/README.md`. If it supersedes an ADR, set the old one's status to
   `superseded by NNNN`.
5. Small, local decisions go to `docs/DECISIONS.md` instead (numbered, one paragraph).
