---
status: accepted
date: 2026-12-08
---

# 0007 — Reversible PII pseudonymisation before cloud model calls

## Context and problem statement
Offers contain recruiters' names, emails and phones; the profile contains the candidate's contact data. Spec §12 asks for PII redaction before sending data to providers outside the `local`/`azure` profiles, yet the generated CV must still contain the candidate's own contact details.

## Decision drivers
- no raw contact data at third-party providers
- the output stays usable
- no heavy NLP model by default

## Considered options
1. Presidio (spaCy models) redaction
2. Regex pseudonymisation with placeholders restored afterwards
3. No redaction

## Decision outcome
Chosen: **regex pseudonymisation, Presidio optional**. Emails, phone numbers, PESEL, IBAN and profile URLs are replaced with stable placeholders (`[EMAIL_1]`) in model inputs and restored in the outputs; a placeholder that belongs to someone else (e.g. the recruiter) is never restored into the CV or message. `config/guardrails.yaml` selects the engine and the profiles it applies to.

### Consequences
- Bad / trade-off: Regexes miss free-form PII such as names; Presidio can be switched on where that matters.

## Links
- docs/spec.md §12 · `app/guardrails/pii.py`
