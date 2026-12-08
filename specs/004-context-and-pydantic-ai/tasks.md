# 004 — Context budget and the Pydantic AI offer analyst: tasks

- [x] **T1** — `agentkit/context/budget.py` · AC1, AC2 · `tests/unit/test_context_budget.py`
- [x] **T2** — budgets in matcher / writer / reviewer · AC1 · `test_evidence_registry_budget_and_trace`, `tests/unit/test_graph.py`
- [x] **T3** — usage by token counts, Pydantic AI factory and settings · AC5 · `test_factory_builds_real_and_fallback_models`
- [x] **T4** — `TaskAgent` · AC4 · `tests/unit/test_pydantic_agents.py`
- [x] **T5** — offer analyst on `TaskAgent` with the grounding validator · AC3 · `test_offer_agent_asks_then_drops_ungrounded_skills`, `test_appears_in`, graph tests
- [x] **T6** — ADR 0011, constitution, CHANGELOG

## Verification
```bash
uv run pytest -q tests/unit/test_context_budget.py tests/unit/test_pydantic_agents.py tests/unit/test_graph.py
```
