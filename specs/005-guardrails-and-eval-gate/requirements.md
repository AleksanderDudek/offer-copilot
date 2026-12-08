# 005 — Guardrails, prompt-injection evaluation and the eval gate: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §11, §12, §16 stage 10  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
Offers are untrusted text that reaches several models. Before this change the only defence against prompt
injection was isolation in `<untrusted_offer>`; nothing measured how well that held. Contact data (the
candidate's and the recruiter's) went to cloud providers as is, and nothing stopped a recruiter's email from
ending up in the candidate's CV or message. Evaluations ran by hand, so a prompt change could lower quality
without anyone noticing on the PR.

## User stories
- As a candidate, I want instructions hidden in an offer to have no effect on my match or documents, and to see
  when the app removed something from an offer.
- As a candidate, I want my contact details and the recruiter's to stay out of third-party providers' logs, while
  my CV still carries my own details.
- As the maintainer, I want a PR that lowers injection resistance, retrieval quality or golden-set scores to fail.

## Acceptance criteria
- **AC1** — Given an offer longer than `input.max_offer_chars`, when it is analysed, then it is truncated and a
  `GuardrailEvent(kind="input_size", action="truncated")` is recorded.
- **AC2** — Given an offer (job-board skills included) whose heuristic injection score reaches the threshold
  (instructions addressed to AI systems, role markers, prompt exfiltration, score manipulation, hidden Unicode
  tag text; English and Polish; invisible characters removed and look-alikes folded with NFKC first), when it is
  screened, then `guardrail_check` gives a second opinion on the flagged text only, and each instruction is cut
  from its sentence to the end of its paragraph with a visible marker (`action: neutralize`), the run is stopped
  (`block`, the check's cost still recorded) or the event is only recorded (`flag`). A confident benign verdict
  keeps the text only for borderline scores (≤ `model_clear_max_score`) without `never_cleared` rules; an
  unavailable model fails safe.
- **AC3** — Given a call to a provider not in `pii.skip_providers`, when the prompt contains emails, phones,
  PESEL, IBAN / NRB or profile links, then the provider receives placeholders (`[EMAIL_1]`) and the output has
  the values restored; values that appear only inside the offer are restored only for analysis tasks
  (`restore_foreign_for`) and become `[contact removed]` elsewhere — also when they appear outside the block
  (copied into an extracted field), because every node knows the run's offer text. Tool-call arguments replayed
  in a tool loop are redacted again. With `engine: presidio` person names are pseudonymised too and always
  restored; a missing Presidio installation is an error, not a silent no-op.
- **AC4** — Given a draft, when the reviewer checks it, then contact details that are not the candidate's own
  produce a `privacy` issue (blocker with `output.foreign_contacts: block`) and an `output_contact` event; the
  event shows the value masked.
- **AC5** — Given any guardrail action, when a node finishes, then the events are in `state.guardrail_events`,
  emitted as `guardrail_triggered` and attached to the node span.
- **AC6** — Given `evals/injection/cases.yaml` (injected cases with canaries and benign hard negatives), when
  `injection_eval.py` runs, then it reports recall, false-positive rate and per-technique recall
  and the share of flagged attacks whose payload survives neutralising (`heuristics`, free) or, with models,
  attack success rate and the rate of benign offers altered (`pipeline`).
- **AC7** — Given a PR touching prompts, config, the graph, guardrails, agentkit, retrieval, KG or evals, when
  CI runs, then the injection heuristics and the chunking experiment (and the golden set if a key is set) run,
  and `evals/gate.py` fails the job when a result falls outside `evals/baseline/*.json` or a required result is
  missing; the comparison table goes to the job summary. The job writes results to a fresh directory, so files
  committed in the PR cannot stand in for them; a golden run stopped by the cost cap or limited to a subset
  does not pass.

## Out of scope
- Domain allowlist changes (already in mcp-offers), API-level rate limiting and auth (stage 11).
- A trained injection classifier; Presidio in the default install.

## Constitution check
- [x] LLM calls only through `agentkit.llm` — `guardrail_check` is a task in `models.yaml` with a versioned prompt
- [x] Data and network access only through MCP tools — guardrails work on text already in the graph state
- [x] Provenance — unchanged; neutralised text is marked, not rewritten
- [x] Untrusted input isolated — the guardrail model sees the offer inside `<untrusted_offer>` too
- [x] Secrets and PII — pseudonymisation at the model layer; events never carry raw contact data
- [x] Testable without API keys — fake provider scripts `InjectionVerdict`; heuristics mode is deterministic
