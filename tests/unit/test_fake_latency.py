"""specs/012 AC5: the fake provider can answer after a set latency without blocking the event loop, so a load test
on fake models measures the API's concurrency rather than a thread pool's; its call log can be bounded."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent

from agentkit.llm.fake import FakeChatModel, function_model

LATENCY = 0.2
CONCURRENT = 64


class Answer(BaseModel):
    value: int


async def timed(call: Callable[[], Awaitable[Any]]) -> float:
    start = time.perf_counter()
    await call()
    return time.perf_counter() - start


async def overlap(call: Callable[[], Awaitable[Any]]) -> tuple[list[float], float]:
    start = time.perf_counter()
    each = await asyncio.gather(*(timed(call) for _ in range(CONCURRENT)))
    return each, time.perf_counter() - start


def check(each: list[float], total: float) -> None:
    assert min(each) >= LATENCY * 0.95, "every call waits the latency"
    assert total < 1.0, f"{CONCURRENT} calls at {LATENCY}s took {total:.2f}s: they did not overlap"


async def test_plain_calls_overlap() -> None:
    fake = FakeChatModel(responder="hello there", latency_s=LATENCY)
    check(*await overlap(lambda: fake.ainvoke("hi")))
    assert len(fake.calls) == CONCURRENT


async def test_streamed_calls_wait_before_the_first_chunk_and_overlap() -> None:
    fake = FakeChatModel(responder="one two three", latency_s=LATENCY)

    async def stream() -> str:
        return "".join([str(chunk.content) async for chunk in fake.astream("hi")])

    assert await stream() == "one two three"
    check(*await overlap(stream))


async def test_structured_calls_overlap() -> None:
    fake = FakeChatModel(responder=Answer(value=7), latency_s=LATENCY)
    structured = fake.with_structured_output(Answer)
    assert await structured.ainvoke("hi") == Answer(value=7)
    check(*await overlap(lambda: structured.ainvoke("hi")))


async def test_pydantic_ai_calls_overlap() -> None:
    fake = FakeChatModel(responder=Answer(value=3), latency_s=LATENCY)
    agent = Agent(function_model(fake, Answer), output_type=Answer)
    assert (await agent.run("hi")).output == Answer(value=3)
    check(*await overlap(lambda: agent.run("hi")))


def test_sync_calls_wait_too() -> None:
    fake = FakeChatModel(responder="x", latency_s=LATENCY)
    start = time.perf_counter()
    fake.invoke("hi")
    assert time.perf_counter() - start >= LATENCY * 0.95


async def test_no_latency_by_default() -> None:
    fake = FakeChatModel(responder="x")
    _, total = await overlap(lambda: fake.ainvoke("hi"))
    assert total < 0.5


@pytest.mark.parametrize("limit", [1, 5])
def test_the_call_log_can_be_bounded(limit: int) -> None:
    fake = FakeChatModel(responder="x", max_calls=limit)
    bound = fake.bind_tools([])  # a bound copy logs into the same, bounded list
    for i in range(12):
        (fake if i % 2 else bound).invoke(f"call {i}")
    assert len(fake.calls) == limit
    assert fake.calls[-1]["messages"][-1].content == "call 11"
