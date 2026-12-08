# 004 — Context budget and the Pydantic AI offer analyst: design

## Approach
- `agentkit/context/budget.py`: `estimate_tokens` (chars / 3.5, no tokenizer), `fit_text`, `remaining(budget,
  *fixed)`, `ContextItem` (content + header + score + pinned), `dedupe` (exact / contained, pinned and
  higher score win), `edge_order`, `select(items, budget)`, `record_selection` (span attributes).
- `EvidenceRegistry.selection/render(budget_tokens=, prefer=)`; matcher, writer and reviewer compute the
  budget with `context_budget(task)` (from `models.yaml`) minus their fixed parts; the writer also caps the
  base CV at a third of its budget.
- `agentkit/llm`: `TokenCounts` and count-based `record_usage`; `LLMOutputError.counts`;
  `provider_features.pydantic_ai_settings` / `pydantic_ai_output_mode`; registry `build_pydantic_ai_model`,
  `Candidate.build_pydantic_ai`, `get_pydantic_ai_model`; `fake.function_model`; `agents.TaskAgent`.
- `app/graph/nodes/offer_analyst.py`: `offer_agent = TaskAgent("offer_extraction", OfferSpec)` with the
  `grounded_offer` validator; dependencies carry the offer text.

## Alternatives considered
- Pydantic AI's `FallbackModel` for fallbacks — kept for `get_pydantic_ai_model`, but `TaskAgent` walks the
  candidates itself to record usage per model and apply the same retry rules as the LangChain path.
- A real tokenizer — rejected: provider-specific, and the budget is a soft cap.
