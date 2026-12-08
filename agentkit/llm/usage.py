"""Token usage, cost and per-run budget.

``record_usage`` turns a model call into a ``UsageRecord`` — from LangChain messages (``usage_metadata``) or
from :class:`TokenCounts` (Pydantic AI runs) — emits an ``llm_called`` event, logs it, and charges the active
run budget.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import BaseMessage

from agentkit.llm.config import ModelSpec, split_model_id
from agentkit.llm.records import UsageRecord
from agentkit.tracing import current_trace_id, emit, record_generation, trace_url

log = logging.getLogger(__name__)


class BudgetExceededError(RuntimeError):
    """The run spent more than its configured USD budget."""


@dataclass
class RunBudget:
    limit_usd: float | None
    spent_usd: float = 0.0
    records: list[UsageRecord] = field(default_factory=list)

    def charge(self, record: UsageRecord) -> None:
        self.spent_usd += record.cost_usd
        self.records.append(record)

    def ensure_available(self) -> None:
        if self.limit_usd is not None and self.spent_usd >= self.limit_usd:
            raise BudgetExceededError(
                f"run budget exhausted: spent ${self.spent_usd:.4f} of ${self.limit_usd:.2f} "
                "(raise MAX_COST_PER_RUN_USD to allow more)"
            )


_budget: ContextVar[RunBudget | None] = ContextVar("run_budget", default=None)


@contextmanager
def budget_scope(limit_usd: float | None, spent_usd: float = 0.0) -> Iterator[RunBudget]:
    budget = RunBudget(limit_usd=limit_usd, spent_usd=spent_usd)
    token = _budget.set(budget)
    try:
        yield budget
    finally:
        _budget.reset(token)


def ensure_budget() -> None:
    budget = _budget.get()
    if budget is not None:
        budget.ensure_available()


CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class TokenCounts:
    """Token usage of one logical call. ``input`` includes cached tokens (LangChain and Pydantic AI agree)."""

    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    estimated: bool = False

    def __add__(self, other: TokenCounts) -> TokenCounts:
        return TokenCounts(
            self.input + other.input,
            self.output + other.output,
            self.cache_read + other.cache_read,
            self.cache_write + other.cache_write,
            self.estimated or other.estimated,
        )

    @classmethod
    def estimate(cls, messages: Iterable[BaseMessage], output_text: str) -> TokenCounts:
        """Rough counts for a response that carried none (4 characters ≈ 1 token, rounded up)."""
        chars_in = sum(len(m.text) for m in messages)
        return cls(-(-chars_in // CHARS_PER_TOKEN), -(-len(output_text) // CHARS_PER_TOKEN), estimated=True)

    @property
    def empty(self) -> bool:
        return not (self.input or self.output)

    @classmethod
    def of_messages(cls, messages: Iterable[BaseMessage | None]) -> TokenCounts:
        total = cls()
        for m in messages:
            total = total + cls(*token_counts(m))
        return total


def token_counts(message: BaseMessage | None) -> tuple[int, int, int, int]:
    """(input, output, cache_read, cache_write) from LangChain ``usage_metadata``.

    LangChain reports ``input_tokens`` *including* cached tokens, with the split in
    ``input_token_details``.
    """
    meta: Any = getattr(message, "usage_metadata", None) or {}
    details: Any = meta.get("input_token_details") or {}
    return (
        int(meta.get("input_tokens") or 0),
        int(meta.get("output_tokens") or 0),
        int(details.get("cache_read") or 0),
        int(details.get("cache_creation") or 0),
    )


def compute_cost(
    spec: ModelSpec, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0
) -> float:
    uncached = max(0, input_tokens - cache_read - cache_write)
    price_read = spec.price_cache_read if spec.price_cache_read is not None else spec.price_in
    price_write = spec.price_cache_write if spec.price_cache_write is not None else spec.price_in
    cost = (
        uncached * spec.price_in
        + cache_read * price_read
        + cache_write * price_write
        + output_tokens * spec.price_out
    ) / 1_000_000
    return round(cost, 8)


def record_usage(
    *,
    task: str,
    model_id: str,
    spec: ModelSpec,
    messages: Iterable[BaseMessage | None] = (),
    counts: TokenCounts | None = None,
    latency_ms: int,
    fallback_index: int = 0,
    errors: list[str] | None = None,
    prompts: list[str] | None = None,
    ok: bool = True,
) -> UsageRecord:
    """Usage of one logical call (retries included) — summed from ``messages``, or given as ``counts`` —
    emitted, traced and charged to the run budget."""
    c = counts if counts is not None else TokenCounts.of_messages(messages)
    tin, tout, cread, cwrite = c.input, c.output, c.cache_read, c.cache_write
    provider, model = split_model_id(model_id)
    record = UsageRecord(
        task=task,
        provider=provider,
        model=model,
        input_tokens=tin,
        output_tokens=tout,
        cache_read_tokens=cread,
        cache_write_tokens=cwrite,
        cost_usd=compute_cost(spec, tin, tout, cread, cwrite),
        latency_ms=latency_ms,
        fallback_index=fallback_index,
        errors=errors or [],
        prompts=prompts or [],
        ok=ok,
        estimated=c.estimated,
        trace_id=current_trace_id(),
    )
    budget = _budget.get()
    if budget is not None:
        budget.charge(record)
    record_generation(
        task=task,
        provider=provider,
        model=model,
        input_tokens=tin,
        output_tokens=tout,
        cache_read_tokens=cread,
        cache_write_tokens=cwrite,
        cost_usd=record.cost_usd,
        latency_ms=latency_ms,
        prompts=record.prompts,
        fallback_index=fallback_index,
        errors=record.errors,
        ok=ok,
    )
    emit("llm_called", {**record.model_dump(mode="json"), "trace_url": trace_url(record.trace_id)})
    log.info(
        "llm call",
        extra={
            "task": task,
            "provider": provider,
            "model": model,
            "input_tokens": tin,
            "output_tokens": tout,
            "cost_usd": record.cost_usd,
            "latency_ms": latency_ms,
            "fallback_index": fallback_index,
        },
    )
    return record


def summarize_usage(records: Iterable[UsageRecord | dict[str, Any]]) -> dict[str, Any]:
    """Aggregate per task and per provider:model, for ``GET /runs/{id}`` and eval reports."""
    by_task: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    total = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "latency_ms": 0}
    for raw in records:
        r = raw if isinstance(raw, UsageRecord) else UsageRecord.model_validate(raw)
        for bucket, key in ((by_task, r.task), (by_model, f"{r.provider}:{r.model}")):
            agg = bucket.setdefault(
                key, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "latency_ms": 0}
            )
            agg["calls"] += 1
            agg["input_tokens"] += r.input_tokens
            agg["output_tokens"] += r.output_tokens
            agg["cost_usd"] = round(agg["cost_usd"] + r.cost_usd, 8)
            agg["latency_ms"] += r.latency_ms
        total["calls"] += 1
        total["input_tokens"] += r.input_tokens
        total["output_tokens"] += r.output_tokens
        total["cost_usd"] = round(float(total["cost_usd"]) + r.cost_usd, 8)
        total["latency_ms"] += r.latency_ms
    return {"total": total, "by_task": by_task, "by_model": by_model}
