"""Task-level LLM calls with explicit fallback, usage accounting and structured-output repair.

* ``get_structured(task, Schema)``: native structured output when the model has the capability,
  otherwise JSON mode (schema in the prompt) + Pydantic validation; either way one repair round
  with the validation error before giving up on that model.
* ``get_text(task)``: free text (e.g. the writer, which works on models without structured output).
* ``get_tool_caller(task, tools)``: one model turn with tools bound (for bounded agent loops).

Each walks the task's candidates (primary, then fallbacks). A candidate is abandoned on 429/5xx,
timeouts, connection errors, refusals, missing credentials or unrepairable output; any other error
(e.g. HTTP 400) is a bug and is raised immediately. Every paid attempt becomes a ``UsageRecord``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import httpx
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from pydantic import BaseModel, ValidationError

from agentkit.context.redaction import Redactor, redact_messages, redactor_for, restore_value
from agentkit.llm import provider_features
from agentkit.llm.concurrency import provider_slot
from agentkit.llm.records import UsageRecord
from agentkit.llm.registry import (
    DEFAULT_PROFILE,
    Candidate,
    MissingCredentialsError,
    UnsupportedProviderError,
    get_candidates,
)
from agentkit.llm.streaming import DeltaBuffer, OnDelta, stream_message
from agentkit.llm.usage import TokenCounts, ensure_budget, record_usage
from agentkit.prompts import capture_prompts
from agentkit.tracing import emit
from agentkit.tracing.logging import exception_summary

log = logging.getLogger(__name__)


MessagesArg = Sequence[BaseMessage] | Callable[[str], Sequence[BaseMessage]]
Paid = Sequence[BaseMessage] | TokenCounts
"""What one attempt paid for: the raw LangChain responses, or token counts (Pydantic AI)."""
"""Messages, or a builder taking the answering provider (lets prompts have per-provider variants)."""

RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
_RETRYABLE_NAMES = (
    "RateLimit",
    "Overloaded",
    "Timeout",
    "APIConnectionError",
    "InternalServerError",
    "ServiceUnavailable",
    "ResourceExhausted",
    "ConnectError",
    "ConnectionError",  # pydantic_ai.exceptions.ModelConnectionError
    "Unavailable",  # pydantic_ai.exceptions.ModelUnavailableError / ModelOverloadedError
    "ServerError",  # pydantic_ai.exceptions.ModelServerError
)


class LLMOutputError(RuntimeError):
    """A model answered, but not usefully. ``messages`` (LangChain) or ``counts`` (Pydantic AI) keep the paid
    usage for accounting."""

    def __init__(
        self, message: str, messages: Sequence[BaseMessage] = (), counts: TokenCounts | None = None
    ) -> None:
        super().__init__(message)
        self.messages = list(messages)
        self.counts = counts

    @property
    def paid(self) -> bool:
        return bool(self.messages) or bool(self.counts and (self.counts.input or self.counts.output))


class StructuredOutputError(LLMOutputError):
    pass


class RefusalError(LLMOutputError):
    pass


class AllModelsFailedError(RuntimeError):
    def __init__(self, task: str, errors: list[str]) -> None:
        super().__init__(f"all models failed for task {task!r}: " + " | ".join(errors))
        self.task = task
        self.errors = errors


def is_retryable(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            LLMOutputError,
            MissingCredentialsError,
            UnsupportedProviderError,
            TimeoutError,
            httpx.TimeoutException,
        ),
    ):
        return True
    if isinstance(exc, httpx.TransportError):
        return True
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status in RETRYABLE_STATUS
    return any(n in type(exc).__name__ for n in _RETRYABLE_NAMES)


@dataclass
class CallResult[R]:
    value: R
    usage: list[UsageRecord] = field(default_factory=list)
    model_id: str = ""

    @property
    def cost_usd(self) -> float:
        return sum(u.cost_usd for u in self.usage)


def _build_messages(messages: MessagesArg, provider: str) -> list[BaseMessage]:
    return list(messages(provider) if callable(messages) else messages)


def _messages_for(cand: Candidate, messages: MessagesArg) -> tuple[list[BaseMessage], Redactor | None]:
    """The messages as this candidate receives them: redacted when its provider is not trusted with PII
    (``agentkit.context.redaction``), then provider-prepared (prompt caching markers)."""
    r = redactor_for(cand.provider)
    msgs = redact_messages(_build_messages(messages, cand.provider), r)
    return provider_features.prepare_messages(msgs, cand.lc_provider, cand.spec), r


async def _run_candidates[R](
    task: str,
    candidates: list[Candidate],
    attempt: Callable[[Candidate], Awaitable[tuple[R, Paid]]],
    *,
    require: str | None = None,
) -> CallResult[R]:
    errors: list[str] = []
    usage: list[UsageRecord] = []
    for cand in candidates:
        if require and require not in cand.spec.caps:
            errors.append(f"{cand.model_id}: lacks capability {require!r}")
            continue
        ensure_budget()
        started = time.monotonic()
        prompt_refs: list[str] = []
        try:
            # Waiting for a provider slot (max_concurrency) is not the call's time: neither the timeout nor the
            # recorded latency include it.
            async with provider_slot(cand.provider, cand.max_concurrency):
                ensure_budget()  # again: calls that held the slot meanwhile may have spent the rest
                started = time.monotonic()
                with capture_prompts() as prompt_refs:
                    async with asyncio.timeout(cand.task.timeout_s * (cand.task.max_retries + 1) + 10):
                        value, paid = await attempt(cand)
        except Exception as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            if isinstance(exc, LLMOutputError) and exc.paid:
                usage.append(
                    record_usage(
                        task=task,
                        model_id=cand.model_id,
                        spec=cand.spec,
                        messages=exc.messages,
                        counts=exc.counts,
                        latency_ms=elapsed,
                        fallback_index=cand.index,
                        errors=list(errors),
                        prompts=list(prompt_refs),
                        ok=False,
                    )
                )
            if not is_retryable(exc):
                raise
            reason = (
                f"{cand.model_id}: {exception_summary(exc)}"  # validation errors quote the model's output
            )
            errors.append(reason)
            log.warning(
                "model failed, trying next", extra={"task": task, "model": cand.model_id, "error": reason}
            )
            emit("llm_fallback", {"task": task, "model": cand.model_id, "error": reason})
            continue
        elapsed = int((time.monotonic() - started) * 1000)
        usage.append(
            record_usage(
                task=task,
                model_id=cand.model_id,
                spec=cand.spec,
                messages=() if isinstance(paid, TokenCounts) else paid,
                counts=paid if isinstance(paid, TokenCounts) else None,
                latency_ms=elapsed,
                fallback_index=cand.index,
                errors=list(errors),
                prompts=list(prompt_refs),
            )
        )
        return CallResult(value=value, usage=usage, model_id=cand.model_id)
    raise AllModelsFailedError(task, errors)


# --------------------------------------------------------------------------------------------
# JSON helpers
# --------------------------------------------------------------------------------------------

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """Parse the first JSON object in ``text`` (tolerates code fences and surrounding prose)."""
    m = _FENCE.search(text)
    candidate = m.group(1) if m else text
    start, end = candidate.find("{"), candidate.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in model output")
    return json.loads(candidate[start : end + 1])


def json_instructions(schema: type[BaseModel]) -> str:
    return (
        "Respond with exactly one JSON object that validates against this JSON Schema. "
        "No prose, no code fences.\n<json_schema>\n"
        + json.dumps(schema.model_json_schema(), ensure_ascii=False)
        + "\n</json_schema>"
    )


def _repair_prompt(error: object) -> HumanMessage:
    return HumanMessage(
        content=f"Your previous answer did not validate against the schema:\n{str(error)[:1500]}\n"
        "Reply with only the corrected JSON object."
    )


def _check(raw: BaseMessage, paid: list[BaseMessage]) -> None:
    if provider_features.is_refusal(raw):
        raise RefusalError("model refused the request", paid)
    if provider_features.is_truncated(raw):
        log.warning("model output hit max_tokens", extra={"model": getattr(raw, "response_metadata", {})})


# --------------------------------------------------------------------------------------------
# Structured output
# --------------------------------------------------------------------------------------------


class StructuredTask[T: BaseModel]:
    def __init__(
        self,
        task: str,
        schema: type[T],
        overrides: Mapping[str, str] | None = None,
        profile: str | None = DEFAULT_PROFILE,
    ) -> None:
        self.task = task
        self.schema = schema
        self.overrides = overrides
        self.profile = profile

    async def ainvoke(self, messages: MessagesArg) -> CallResult[T]:
        cands = get_candidates(self.task, self.overrides, self.profile)
        return await _run_candidates(self.task, cands, lambda c: self._attempt(c, messages))

    async def _attempt(self, cand: Candidate, messages: MessagesArg) -> tuple[T, list[BaseMessage]]:
        msgs, r = _messages_for(cand, messages)
        value, paid = await self._answer(cand, msgs)
        return restore_value(value, r, self.task), paid

    async def _answer(self, cand: Candidate, msgs: list[BaseMessage]) -> tuple[T, list[BaseMessage]]:
        model = cand.build()
        paid: list[BaseMessage] = []
        if "structured_output" in cand.spec.caps:
            method = provider_features.structured_output_method(cand.lc_provider)
            kwargs: dict[str, Any] = {"include_raw": True}
            if method:
                kwargs["method"] = method
            out: dict[str, Any] = cast(
                dict[str, Any], await model.with_structured_output(self.schema, **kwargs).ainvoke(msgs)
            )
            raw: BaseMessage = out["raw"]
            paid.append(raw)
            _check(raw, paid)
            if out.get("parsed") is not None:
                parsed = out["parsed"]
                value = parsed if isinstance(parsed, self.schema) else self.schema.model_validate(parsed)
                return value, paid
            error: object = out.get("parsing_error") or "empty structured output"
            followup = [*msgs, AIMessage(content=raw.text or "(no output)"), _repair_prompt(error)]
            repaired = await model.ainvoke(followup)
            paid.append(repaired)
            _check(repaired, paid)
            try:
                return self.schema.model_validate(extract_json(repaired.text)), paid
            except (ValidationError, ValueError) as exc:
                raise StructuredOutputError(f"invalid structured output after repair: {exc}", paid) from exc

        # JSON mode: the schema travels in the prompt.
        msgs = [*msgs, HumanMessage(content=json_instructions(self.schema))]
        raw = await model.ainvoke(msgs)
        paid.append(raw)
        _check(raw, paid)
        try:
            return self.schema.model_validate(extract_json(raw.text)), paid
        except (ValidationError, ValueError) as exc:
            first_error: Exception = exc
        repaired = await model.ainvoke([*msgs, AIMessage(content=raw.text), _repair_prompt(first_error)])
        paid.append(repaired)
        _check(repaired, paid)
        try:
            return self.schema.model_validate(extract_json(repaired.text)), paid
        except (ValidationError, ValueError) as exc:
            raise StructuredOutputError(f"invalid JSON output after repair: {exc}", paid) from exc


def get_structured[T: BaseModel](
    task: str,
    schema: type[T],
    overrides: Mapping[str, str] | None = None,
    profile: str | None = DEFAULT_PROFILE,
) -> StructuredTask[T]:
    return StructuredTask(task, schema, overrides, profile)


# --------------------------------------------------------------------------------------------
# Free text
# --------------------------------------------------------------------------------------------


class TextTask:
    def __init__(
        self, task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
    ) -> None:
        self.task = task
        self.overrides = overrides
        self.profile = profile

    async def ainvoke(self, messages: MessagesArg, on_delta: OnDelta | None = None) -> CallResult[str]:
        """``on_delta(text, attempt)`` streams the answer while it is written (restored, whitespace-aligned,
        coalesced; see ``agentkit.llm.streaming``). The result is the same as without it."""
        cands = get_candidates(self.task, self.overrides, self.profile)
        return await _run_candidates(self.task, cands, lambda c: self._attempt(c, messages, on_delta))

    async def _attempt(
        self, cand: Candidate, messages: MessagesArg, on_delta: OnDelta | None = None
    ) -> tuple[str, list[BaseMessage] | TokenCounts]:
        msgs, r = _messages_for(cand, messages)
        if on_delta is None:
            raw: AIMessage = await cand.build().ainvoke(msgs)
        else:
            restore = (lambda text: r.restore(text, self.task)) if r else (lambda text: text)
            raw = await stream_message(cand.build(), msgs, DeltaBuffer(on_delta, cand.index, restore))
        paid: list[BaseMessage] = [raw]
        _check(raw, paid)
        if not raw.text.strip():
            raise LLMOutputError("empty response", paid)
        value = restore_value(raw.text, r, self.task)
        counts = TokenCounts.of_messages(paid)
        if on_delta is not None and counts.empty:
            # a stream that carried no usage: charge an estimate rather than nothing
            log.warning("streamed response had no token counts; estimating", extra={"model": cand.model_id})
            return value, TokenCounts.estimate(msgs, raw.text)
        return value, paid


def get_text(
    task: str, overrides: Mapping[str, str] | None = None, profile: str | None = DEFAULT_PROFILE
) -> TextTask:
    return TextTask(task, overrides, profile)


# --------------------------------------------------------------------------------------------
# Tool calling (one turn)
# --------------------------------------------------------------------------------------------


class ToolTask:
    def __init__(
        self,
        task: str,
        tools: Sequence[Any],
        overrides: Mapping[str, str] | None = None,
        profile: str | None = DEFAULT_PROFILE,
    ) -> None:
        self.task = task
        self.tools = list(tools)
        self.overrides = overrides
        self.profile = profile

    async def ainvoke(self, messages: MessagesArg) -> CallResult[AIMessage]:
        cands = get_candidates(self.task, self.overrides, self.profile)
        return await _run_candidates(self.task, cands, lambda c: self._attempt(c, messages), require="tools")

    async def _attempt(self, cand: Candidate, messages: MessagesArg) -> tuple[AIMessage, list[BaseMessage]]:
        msgs, r = _messages_for(cand, messages)
        raw = await cand.build().bind_tools(self.tools).ainvoke(msgs)
        paid: list[BaseMessage] = [raw]
        _check(raw, paid)
        assert isinstance(raw, AIMessage)
        return restore_value(raw, r, self.task), paid


def get_tool_caller(
    task: str,
    tools: Sequence[Any],
    overrides: Mapping[str, str] | None = None,
    profile: str | None = DEFAULT_PROFILE,
) -> ToolTask:
    return ToolTask(task, tools, overrides, profile)
