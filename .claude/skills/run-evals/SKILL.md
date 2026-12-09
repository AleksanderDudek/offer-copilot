---
name: run-evals
description: Run Offer Copilot evaluations and summarise the difference against the baseline from main (retrieval ablation, injection set, golden set, eval-gate). Use after changing prompts, models, retrieval or graph code.
---

# Run evaluations

1. Stack: `docker compose up -d postgres`; `uv run python scripts/ingest.py`; `uv run python scripts/build_graph.py`.
2. Free checks first (no API key, no cost):
   - `uv run python evals/rag_ablation.py` (retrieval-only RAG vs GraphRAG),
   - `uv run python evals/injection_eval.py --mode deterministic`.
3. **Ask before spending money.** Then `uv run python evals/run_evals.py --max-cost <usd> [--profile cheap]`
   (`--profile local` for a free local run on Ollama; `--judge-model` for a stronger judge).
4. Gate: `uv run python evals/gate.py` compares the newest results with `evals/baseline/*.json`
   (fails when a check is outside its `min`/`max` bound, or a `--require`d baseline has no result).
5. Summarise for the PR: metrics vs thresholds and vs baseline (exact numbers), failing golden cases with the
   likely cause (extraction / retrieval / matching / writing), cost and p95 latency per task.
6. Only when the change is an intended improvement and the user agrees: `uv run python evals/gate.py --update`.
