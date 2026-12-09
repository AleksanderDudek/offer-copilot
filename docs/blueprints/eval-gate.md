# Blueprint: the eval gate in CI

## Problem

A prompt edit, a new model or a retrieval change can lower quality without breaking a single unit test, and users
find out first. Running the whole golden set on every pull request is slow, costs money and varies from run to run,
so a gate built on it either blocks for noise or gets switched off.

## Shape

- **Results as files.** Every evaluation writes one JSON result: its kind, the conditions it ran under (profile,
  case set) and aggregate metrics.
- **Baselines as files.** Per evaluation, a baseline lists metric paths with a `min` or `max` bound, a tolerance,
  and the conditions a result must match to be judged by it, so a cheap run is never judged against the full set's
  numbers.
- **The gate.** For each baseline, the newest matching result: a check outside its bound fails, and a required
  baseline without a result fails too. Moving the bounds (`--update`) sets each one to the newest value less the
  baseline's tolerance, so a later drop beyond the tolerance fails.
- **Two cadences.** Each pull request that touches prompts, configuration, the graph, guardrails, retrieval or the
  evaluations runs a small smoke
  subset on a cheap profile, which blocks the merge; the full set runs nightly and reports without failing.
- **Free checks first.** Deterministic evaluations (retrieval ablation, prompt-injection heuristics) run without a
  key in the same workflow, so every gated pull request gets them even when no key is configured.
- **Bounds move by review.** A baseline changes only in a pull request that a person approves.

## In this repository

- The gate: `code: evals/gate.py::newest`, `code: evals/gate.py::matches` and `code: evals/gate.py::check`; run
  it with `cmd: uv run python evals/gate.py`.
- Baselines: `dir: evals/baseline`, the pull-request subset `result: evals/baseline/golden-smoke.json`.
- Evaluations: `cmd: uv run python evals/run_evals.py --profile cheap` (golden set),
  `cmd: uv run python evals/rag_ablation.py`, `cmd: uv run python evals/injection_eval.py --mode heuristics`; the
  synthetic golden cases in `dir: evals/golden` (`doc: docs/adr/0015-synthetic-golden-set.md`).
- CI: `code: .github/workflows/eval-gate.yml` (pull requests) and `code: .github/workflows/evals.yml` (nightly).
- The agent side: the `doc: .claude/skills/run-evals/SKILL.md` skill and the `doc: .claude/agents/eval-analyst.md`
  subagent explain a regression before anyone changes a bound.

## Reuse

1. Make each evaluation write a result in this shape (`kind`, `meta`, `aggregate`) to a results folder.
2. Write a baseline per evaluation with the metrics that matter and their thresholds; copy `dir: evals/baseline`
   as a starting point.
3. Copy `code: evals/gate.py` (it reads only JSON files) and the two workflows; set the path filter to where your
   prompts, model configuration and retrieval live.
4. Keep the pull-request subset small enough to cost cents, and pin the third-party actions.

## Tests

- The gate's rules: `test: tests/unit/test_eval_gate.py::test_gate_passes_fails_and_requires`,
  `test: tests/unit/test_eval_gate.py::test_newest_matching_result_wins`,
  `test: tests/unit/test_eval_gate.py::test_the_smoke_baseline_matches_a_smoke_run_and_the_full_one_does_not`.
- Bounds: `test: tests/unit/test_eval_gate.py::test_update_moves_bounds_with_tolerance`.
- The workflows: `test: tests/unit/test_workflows.py::test_the_pr_gate_runs_and_requires_the_golden_smoke_subset`,
  `test: tests/unit/test_workflows.py::test_evals_run_nightly_with_defaults_and_a_guarded_golden_step`.
- Private cases stay out: `test: tests/unit/test_golden_set.py::test_a_private_run_never_stands_in_for_the_baseline`.

## Pitfalls

- **The judge must not be the writer** (DECISIONS 8): a model grading its own output is lenient; give the judge
  its own task and a different model.
- **A small local model is a smoke test, not a verdict** (DECISIONS 52): four runs on the same code spread
  grounding over 0.84–1.0; judge a writer-side miss on a second run before looking for a cause.
- **The nightly set reports, the smoke subset gates** (DECISIONS 59): real models vary, so the expensive run fails
  a step, not the workflow; results are artifacts, never commits.
- **Pin what runs in CI** (DECISIONS 55): a moved tag on a third-party action changes the gate without a pull
  request.
