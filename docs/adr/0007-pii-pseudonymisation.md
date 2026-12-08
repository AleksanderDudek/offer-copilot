---
status: accepted
date: 2026-12-08
---

# 0007 — Reversible PII pseudonymisation before cloud model calls

## Context and problem statement
Offers contain recruiters' names, emails and phones; the profile contains the candidate's contact data. Spec §12 asks for PII redaction before sending data to providers outside the `local`/`azure` profiles, yet the generated CV must still contain the candidate's own contact details, and a recruiter's contact data must never end up in the candidate's documents.

## Decision drivers
- no raw contact data at third-party providers
- the output stays usable (the CV keeps the candidate's own details)
- no call site can forget it
- no heavy NLP model by default

## Considered options
1. Presidio (spaCy models) redaction everywhere
2. Regex pseudonymisation with placeholders restored afterwards, Presidio as an opt-in for names
3. No redaction

## Decision outcome
Chosen: **option 2, applied at the model layer**.

- Emails, phone numbers, PESEL (checksum), IBAN / Polish NRB (mod 97) and profile URLs are replaced with stable placeholders (`[EMAIL_1]`) in every message sent to a provider not listed in `pii.skip_providers` (`ollama`, `vllm`, `azure`) — message text, content blocks and, on assistant turns replayed in a tool loop, tool-call arguments — and restored in what comes back: text, tool-call arguments and structured outputs alike.
- `agentkit` defines only a `Redactor` protocol and a context-variable scope (`agentkit.context.redaction`); `get_structured`, `get_text`, the tool caller and `TaskAgent` apply it. The app's `Pseudonymizer` is opened per node call by `traced`, so no node can skip it and agentkit stays app-agnostic.
- Ownership: a value inside `<untrusted_offer>`, or anywhere in the run's offer text (each node's pseudonymiser gets it as a foreign source, so a recruiter's email copied into an extracted field is still the recruiter's), is someone else's. Its placeholder is restored only for analysis tasks that need it (`pii.restore_foreign_for`: guardrail check, supervisor) and becomes `[contact removed]` everywhere else — `OfferSpec` included, which has no contact field.
- Output check: the reviewer compares contact details in the draft with the candidate's own sources; anything else is a `privacy` issue (blocker by default) and an `output_contact` event with the value masked.
- `engine: presidio` adds person names (Presidio + a spaCy model per language, `pii.presidio`). Names are not contact data, so their placeholders are always restored. Presidio is not in the lock file; selecting it without the package installed fails at startup (the model is preloaded there) rather than silently falling back to regex.
- Every redaction is a `GuardrailEvent(kind="pii")` with counts per kind — never the values.

### Consequences
- Good: one place to audit; the candidate sees in the run timeline that data was pseudonymised.
- Bad / trade-off: regexes miss free-form PII (names without Presidio, street addresses); a model that rewrites a placeholder (`[EMAIL 1]`) leaves it unrestored — visible, not leaked.
- Polish NER (`pl_core_news_lg`) is a ~500 MB download; that is why names are opt-in. Its `analyze` runs synchronously in each model call (tens of ms per prompt once loaded).

## Links
- docs/spec.md §12 · `app/guardrails/pii.py` · `agentkit/context/redaction.py` · `specs/005-guardrails-and-eval-gate`
