---
status: accepted
date: 2026-12-08
---

# 0017 — The tool serves the candidate's own job search, not recruiters

## Context and problem statement
Offer Copilot matches a job offer against a profile and scores the fit. The same mechanics, pointed the other way,
would score applicants against an offer: the use the AI Act lists as high-risk (Annex III point 4(a): systems
"intended to be used for the recruitment or selection of natural persons … to analyse and filter job applications,
and to evaluate candidates"), with obligations from 2 December 2027 (Regulation (EU) 2026/1744). The scope has to be
a decision, written down, so that features do not drift into it (spec 013, `docs/governance/ai-act-assessment.md`).

## Decision drivers
- the intended purpose decides the AI Act classification (Article 3(12)), so it must be stated and kept
- a high-risk system needs risk management, data governance, logging, human oversight, registration and a
  conformity assessment: far beyond this project
- a recruiter's use would process many people's data (GDPR, third parties) where today only the candidate's is held
- the product's value is to the candidate: their evidence, their draft, their decision

## Considered options
1. Candidate only: one profile, the candidate's own, the candidate decides; recruiter use out of scope
2. Both sides: a second mode that ranks applicants for an offer
3. Undecided: build what the matching engine allows and classify later

## Decision outcome
Chosen: **option 1**. The system holds one profile (`db/migrations/001_profile.sql` has no owner or tenant column),
cannot compare people, sends nothing to an employer and saves nothing to the tracker without the candidate's
approval, given at the draft or in advance with `options.auto_approve` when the candidate starts the run (R14). Features
that would change that (several profiles, a ranking, sending on the candidate's behalf, a hosted service for others)
need a new ADR and a new AI Act assessment first. The risk register records recruiter use as R12, owned by the
deployer.

### Consequences
- Good: the system stays outside Annex III; the candidate keeps their deployer obligations lifted by Article 2(10)
  while using it for their own job search.
- Good: one profile keeps the data model, access control and retention simple.
- Bad / trade-off: no team or agency features; a careers service that wants several clients runs one instance per
  client.
- Bad / trade-off: nothing technical stops a deployer from loading someone else's CV as "the profile"; the model
  card and this ADR say that use is unsupported.

## Links
- `docs/governance/ai-act-assessment.md`, `docs/governance/risk-register.md` (R12, R13), `docs/governance/model-card.md`
- specs/013-security-and-governance-docs
