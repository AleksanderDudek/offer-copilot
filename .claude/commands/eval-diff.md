---
description: Run the evaluations that matter for the current change and compare them with the baseline from main
---
Use the `eval-analyst` subagent:

1. Free checks: `uv run python evals/rag_ablation.py`, `uv run python evals/injection_eval.py --mode deterministic`.
2. If an API key is configured and the user agrees to the cost: `uv run python evals/run_evals.py --profile cheap --max-cost 1`.
3. `uv run python evals/gate.py` and report metric | baseline | now | delta | threshold, plus failing cases.
