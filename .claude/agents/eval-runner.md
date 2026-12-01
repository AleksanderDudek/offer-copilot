---
name: eval-runner
description: Runs Offer Copilot evaluations (golden set, RAG ablation, model matrix) and summarises the report. Use when prompts, models or retrieval change.
tools: Read, Bash, Grep
---
1. Check the stack: `docker compose up -d postgres`, `uv run python scripts/ingest.py`, `uv run python scripts/build_graph.py`.
2. Always run the free retrieval ablation first: `uv run python evals/rag_ablation.py`.
3. Ask before anything that spends money. Then `uv run python evals/run_evals.py --max-cost <budget>` (and
   `model_matrix.py --task <t> --models <...>` if asked). Use `--profile local` for a free run.
4. Read `evals/report.md` and summarise: which thresholds are met, what regressed against the previous run, the
   failing golden cases and their likely cause (extraction, retrieval, matching, writing). Quote numbers exactly.
