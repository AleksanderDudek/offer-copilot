# 005 — Guardrails, prompt-injection evaluation and the eval gate: design

## Approach
- `config/guardrails.yaml` → `app/guardrails/config.py` (`GUARDRAILS_CONFIG_PATH` overrides the path).
- `app/guardrails/injection.py`: `sanitize` (Unicode tag characters decoded into `hidden` text, every format
  character (category Cf), CGJ and variation selectors removed, NFKC), weighted regex `RULES` (EN/PL), `scan` →
  `InjectionReport`, `neutralize` (from the hit's sentence to the end of its paragraph, visible marker),
  `screen_offer` (heuristics → `guardrail_check` on the flagged excerpts only → policy). The model check fails
  safe (no verdict = injection) and cannot clear high scores or `never_cleared` rules: it reads the attacker's
  own text.
- `app/guardrails/pii.py`: `FINDERS` (checksummed identifiers before phones), `Pseudonymizer` (per node call;
  foreign = inside `<untrusted_offer>` or present in the run's offer text (`foreign_sources`); optional
  `NameFinder`, Presidio-backed, preloaded at startup), `foreign_contacts`, `mask`.
- `agentkit/context/redaction.py`: a `Redactor` protocol and a context-variable scope. `agentkit.llm`
  (structured, text, tool calls, `TaskAgent`) redacts messages for providers outside `skip_providers` and
  restores the result per task — the app plugs its `Pseudonymizer` in, agentkit stays app-agnostic. Replayed
  assistant turns are redacted including tool-call arguments and content blocks.
- Nodes: `traced` opens the redaction scope (with the run's offer text as foreign source) and collects
  `guardrail_events` (+ `record_events`: SSE, span event, log); offer analyst screens page text and job-board
  skills together; matcher and writer wrap offer-derived fields in `<untrusted_offer>`; reviewer runs
  `contact_check` (the candidate's feedback counts as their own data); supervisor wraps ambiguous input as
  untrusted and does not echo the model's reason.
- `evals/injection_eval.py` + `evals/injection/cases.yaml` (31 cases: 19 injected incl. 3 deliberate misses,
  12 hard negatives). `evals/gate.py` + `evals/baseline/*.json` (`where` selects the comparable results,
  `checks` hold `min`/`max`, `--update` moves bounds with the baseline's tolerance). `EVAL_RESULTS_DIR` points
  evals and gate at a fresh directory in CI. `.github/workflows/eval-gate.yml` runs on PRs by path.

## Alternatives considered
- Redaction inside each node — rejected: easy to miss a call; the model layer sees every prompt.
- LLM-only injection detection — rejected: cost on every offer and itself injectable; heuristics first,
  model only on flagged text.
- Thresholds hard-coded in the gate — rejected: baselines are data, reviewed in the PR that changes them.

## Risks
- Paraphrased or other-language injections pass the heuristics (measured: 3/19 in the set); isolation and
  the extraction validator are the defence there — the pipeline eval measures it (0/19 succeeded on qwen3.5:2b).
- Regex PII misses free-form data (names without Presidio, addresses).
- Cutting to the end of a paragraph can remove benign text after an injection in a one-paragraph offer: safety
  over completeness; the event tells the user.
- Presidio's `analyze` runs synchronously inside model calls (~tens of ms per prompt once loaded).
