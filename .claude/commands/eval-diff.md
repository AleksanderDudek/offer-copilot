---
description: Run the evaluations that matter for the current change and compare them with the baseline from main
---
Use the `eval-analyst` subagent:

1. Free checks: `uv run python evals/rag_ablation.py`, `uv run python evals/injection_eval.py` (heuristics mode),
   `uv run python evals/chunking_experiment.py --embeddings hash:256` (needs `TEST_DATABASE_URL`).
2. If an API key is configured and the user agrees to the cost: `uv run python evals/run_evals.py --profile cheap --max-cost 1`.
3. `uv run python evals/gate.py` (baselines in `evals/baseline/*.json`) and report metric | baseline | now | delta |
   threshold, plus failing cases. Moving a bound is `evals/gate.py --update` plus a reviewed diff — never silently.
