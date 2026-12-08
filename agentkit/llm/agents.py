"""Pydantic AI agents on the task model layer.

A :class:`TaskAgent` is a Pydantic AI agent bound to a *task* instead of a model. ``await agent.run(prompt,
deps=...)`` uses the models configured for the task: the same candidate list (primary, then fallbacks),
capability checks, run budget, prompt-version capture, ``UsageRecord`` per call and generation span as
``get_structured``. Pydantic AI contributes what it is good at — typed output, output validators with
``ModelRetry``, dependencies.

How structured output is requested depends on the answering model (``provider_features.pydantic_ai_output_mode``:
native JSON schema, an output tool, or the schema in the prompt). Pydantic AI fixes that per agent when output
validators are registered, so a ``TaskAgent`` builds one underlying ``Agent`` per mode, lazily, with the same
validators. If a model uses up its output retries, the next candidate is tried.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, NativeOutput, PromptedOutput, ToolOutput
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.usage import RunUsage

from agentkit.context.redaction import redactor_for, restore_value
from agentkit.llm import provider_features
from agentkit.llm.registry import DEFAULT_PROFILE, Candidate, get_candidates
from agentkit.llm.structured import CallResult, StructuredOutputError, _run_candidates
from agentkit.llm.usage import TokenCounts

# Pydantic AI prints a one-off promotional banner to stderr; our stderr carries JSON log lines.
os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

Instructions = str | Callable[[str], str]
"""Instructions, or a builder taking the answering provider (per-provider prompt variants)."""

Validator = Callable[..., Any]


def counts_of(usage: RunUsage) -> TokenCounts:
    """Pydantic AI usage → :class:`TokenCounts` (both count cached tokens inside ``input``)."""
    return TokenCounts(
        input=usage.input_tokens,
        output=usage.output_tokens,
        cache_read=usage.cache_read_tokens,
        cache_write=usage.cache_write_tokens,
    )


class TaskAgent[D, T: BaseModel]:
    def __init__(
        self,
        task: str,
        output_type: type[T],
        *,
        deps_type: type[D],
        name: str | None = None,
        output_retries: int = 1,
    ) -> None:
        self.task = task
        self.output_type = output_type
        self.deps_type = deps_type
        self.name = name or task
        self.output_retries = output_retries
        self._validators: list[Validator] = []
        self._agents: dict[str, Agent[D, T]] = {}

    def output_validator(self, fn: Validator) -> Validator:
        """Register a Pydantic AI output validator (``(ctx, output) -> output``, may raise ``ModelRetry``)."""
        if self._agents:
            raise RuntimeError("register validators before the first run")
        self._validators.append(fn)
        return fn

    def agent(self, mode: str) -> Agent[D, T]:
        """The underlying agent for an output mode (``native`` | ``tool`` | ``prompted``)."""
        if mode not in self._agents:
            spec: Any = {"native": NativeOutput, "tool": ToolOutput, "prompted": PromptedOutput}[mode](
                self.output_type
            )
            agent: Agent[D, T] = Agent(
                name=self.name,
                deps_type=self.deps_type,
                output_type=spec,
                retries={"output": self.output_retries},
            )
            for fn in self._validators:
                agent.output_validator(fn)
            self._agents[mode] = agent
        return self._agents[mode]

    async def _attempt(
        self, cand: Candidate, prompt: str, deps: D, instructions: Instructions | None
    ) -> tuple[T, TokenCounts]:
        model = cand.build_pydantic_ai(self.output_type)
        agent = self.agent(provider_features.pydantic_ai_output_mode(cand.spec))
        text = instructions(cand.provider) if callable(instructions) else instructions
        r = redactor_for(cand.provider)  # PII pseudonymised for providers outside the trusted set
        if r is not None:
            prompt, text = r.redact(prompt), (r.redact(text) if text else text)
        usage = RunUsage()  # filled in place, so a failed run still reports what it paid for
        try:
            result = await agent.run(prompt, model=model, deps=deps, instructions=text, usage=usage)
        except UnexpectedModelBehavior as exc:
            raise StructuredOutputError(f"agent output rejected: {exc}", counts=counts_of(usage)) from exc
        return restore_value(result.output, r, self.task), counts_of(result.usage)

    async def run(
        self,
        prompt: str,
        *,
        deps: D,
        instructions: Instructions | None = None,
        overrides: Mapping[str, str] | None = None,
        profile: str | None = DEFAULT_PROFILE,
    ) -> CallResult[T]:
        """Validated output, usage records and the answering model."""
        cands = get_candidates(self.task, overrides, profile)
        return await _run_candidates(self.task, cands, lambda c: self._attempt(c, prompt, deps, instructions))
