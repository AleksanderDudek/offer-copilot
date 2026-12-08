"""specs/009 AC5: at most ``max_concurrency`` calls per provider are in flight; queueing is not the call's time."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from langchain_core.messages import HumanMessage

from agentkit.llm import get_text
from agentkit.llm.concurrency import in_flight, provider_slot
from agentkit.llm.config import ModelsConfig, ProviderConfig, set_models_config
from agentkit.llm.fake import FakeChatModel


async def test_slots_bound_concurrency() -> None:
    peak = current = 0

    async def work() -> None:
        nonlocal peak, current
        async with provider_slot("p", 2):
            current += 1
            peak = max(peak, current)
            assert in_flight("p", 2) <= 2  # a woken waiter holds its slot before it runs
            await asyncio.sleep(0.01)
            current -= 1

    await asyncio.gather(*(work() for _ in range(6)))
    assert peak == 2


async def test_no_limit_means_no_waiting() -> None:
    async with provider_slot("p", None), provider_slot("p", None):
        pass  # re-entrant and free when unlimited


class Counting:
    """Responder that holds a call for ``hold_s`` (in the model's worker thread) and records the peak overlap."""

    def __init__(self, hold_s: float) -> None:
        self.hold_s = hold_s
        self.lock = threading.Lock()
        self.current = self.peak = 0

    def __call__(self, messages: Any, schema: Any, tools: Any) -> str:
        with self.lock:
            self.current += 1
            self.peak = max(self.peak, self.current)
        time.sleep(self.hold_s)
        with self.lock:
            self.current -= 1
        return "ok"


def _with_limit(cfg: ModelsConfig, limit: int | None) -> None:
    providers = {**cfg.providers, "fake": ProviderConfig(max_concurrency=limit)}
    set_models_config(cfg.model_copy(update={"providers": providers}))


@pytest.mark.parametrize(("limit", "peak"), [(1, 1), (None, 3)])
async def test_model_calls_respect_the_provider_limit(
    fake_config: ModelsConfig, fakes: dict[str, FakeChatModel], limit: int | None, peak: int
) -> None:
    _with_limit(fake_config, limit)
    counting = Counting(hold_s=0.1)
    fakes["primary"].responder = counting
    results = await asyncio.gather(
        *(get_text("writing").ainvoke([HumanMessage(f"call {i}")]) for i in range(3))
    )
    assert counting.peak == peak
    # the last call queued for ~0.2 s behind the others; its recorded latency is only its own ~0.1 s
    assert max(r.usage[0].latency_ms for r in results) < 180


async def test_budget_is_checked_again_after_waiting_for_a_slot(
    fake_config: ModelsConfig, fakes: dict[str, FakeChatModel]
) -> None:
    """Three calls pass the budget check together, then queue on one slot: once the first has spent the budget,
    the queued ones stop instead of overspending."""
    from agentkit.llm import BudgetExceededError, budget_scope

    _with_limit(fake_config, 1)
    fakes["primary"].responder = Counting(hold_s=0.05)
    with budget_scope(limit_usd=1e-9):
        results = await asyncio.gather(
            *(get_text("writing").ainvoke([HumanMessage(f"call {i}")]) for i in range(3)),
            return_exceptions=True,
        )
    assert sum(not isinstance(r, BaseException) for r in results) == 1
    assert sum(isinstance(r, BudgetExceededError) for r in results) == 2
