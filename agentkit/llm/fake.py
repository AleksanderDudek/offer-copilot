"""Deterministic fake chat model (provider ``fake``) for tests and key-less demos.

A ``FakeChatModel`` answers through a *responder*: a callable ``(messages, schema, tools) -> reply``
or a list of replies consumed in order. A reply may be an ``AIMessage``, a Pydantic model, a ``dict``
(serialised to JSON) or a string. ``fail_with`` raises the listed exceptions on the first calls, which is
how router fallback is tested without a network. ``latency_s`` makes every call wait that long before it answers
(``asyncio.sleep`` on the async paths, so concurrent calls overlap: load tests, specs/012; the responder itself
still runs in a worker thread, as LangChain's default async path did); ``max_calls`` keeps
only the newest entries of the call log (a long-running server).

:func:`function_model` exposes the same fake to Pydantic AI as a ``FunctionModel``: the agent's messages are
converted to LangChain messages, so one responder scripts both stacks.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import BaseModel, Field, ValidationError

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import FunctionModel

Responder = Callable[[list[BaseMessage], type[BaseModel] | None, list[Any] | None], Any]

DEFAULT_USAGE = {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200}


class FakeChatModel(BaseChatModel):
    responder: Any = None
    fail_with: list[BaseException] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_USAGE))
    calls: list[dict[str, Any]] = Field(default_factory=list)
    bound_tools: list[Any] | None = None
    stream_usage: bool = True  # False: a streamed answer carries no token counts (some providers)
    fail_mid_stream: list[BaseException] = Field(
        default_factory=list
    )  # raised after the first streamed chunk
    latency_s: float = Field(default=0.0, ge=0)  # wait before every answer (the first chunk of a stream)
    max_calls: int | None = Field(default=None, ge=1)  # keep only the newest calls in ``calls``

    @property
    def _llm_type(self) -> str:
        return "fake"

    # -- core ---------------------------------------------------------------------------------

    def respond(self, messages: list[BaseMessage], schema: type[BaseModel] | None = None) -> AIMessage:
        self.calls.append({"messages": messages, "schema": schema, "tools": self.bound_tools})
        if self.max_calls is not None and len(self.calls) > self.max_calls:
            del self.calls[: len(self.calls) - self.max_calls]  # in place: bound copies share the list
        if self.fail_with:
            raise self.fail_with.pop(0)
        if callable(self.responder):
            out = self.responder(messages, schema, self.bound_tools)
        elif isinstance(self.responder, list):
            if not self.responder:
                raise RuntimeError("FakeChatModel ran out of scripted responses")
            out = self.responder.pop(0)
        else:
            out = self.responder if self.responder is not None else "ok"
        return self._to_message(out)

    def _to_message(self, out: Any) -> AIMessage:
        if isinstance(out, AIMessage):
            msg = out
        elif isinstance(out, BaseModel):
            msg = AIMessage(content=out.model_dump_json())
        elif isinstance(out, (dict, list)):
            msg = AIMessage(content=json.dumps(out))
        else:
            msg = AIMessage(content=str(out))
        if not msg.usage_metadata:
            msg.usage_metadata = dict(self.usage)  # type: ignore[assignment]
        return msg

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._wait()
        return ChatResult(generations=[ChatGeneration(message=self.respond(messages))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        await self._await()
        message = await asyncio.to_thread(
            self.respond, messages
        )  # a responder may block, as LangChain allows
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        self._wait()
        yield from self._chunks(self.respond(messages))

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        await self._await()
        for chunk in self._chunks(await asyncio.to_thread(self.respond, messages)):
            yield chunk

    def _chunks(self, msg: AIMessage) -> Iterator[ChatGenerationChunk]:
        """The scripted answer word by word (whitespace kept); usage rides on the last chunk, as providers do."""
        pieces = re.findall(r"\S+\s*|\s+", msg.text) or [""]
        for i, piece in enumerate(pieces):
            if i == 1 and self.fail_mid_stream:
                raise self.fail_mid_stream.pop(0)
            last = i == len(pieces) - 1
            usage: Any = msg.usage_metadata if last and self.stream_usage else None
            yield ChatGenerationChunk(message=AIMessageChunk(content=piece, usage_metadata=usage))

    def _wait(self) -> None:
        if self.latency_s:
            time.sleep(self.latency_s)

    async def _await(self) -> None:
        if self.latency_s:
            await asyncio.sleep(self.latency_s)

    # -- tool / structured output support ------------------------------------------------------

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> Runnable[LanguageModelInput, AIMessage]:
        # Shallow copy: the bound model shares responder, call log and failure script with its parent.
        return self.model_copy(update={"bound_tools": list(tools)})

    def with_structured_output(
        self, schema: Any, *, include_raw: bool = False, **kwargs: Any
    ) -> Runnable[LanguageModelInput, Any]:
        def answer(value: LanguageModelInput) -> Any:
            messages = self._convert_input(value).to_messages()
            raw = self.respond(messages, schema)
            parsed: Any = None
            error: Exception | None = None
            try:
                parsed = schema.model_validate_json(raw.text)
            except (ValidationError, ValueError) as exc:
                error = exc
            if include_raw:
                return {"raw": raw, "parsed": parsed, "parsing_error": error}
            if error is not None:
                raise error
            return parsed

        def run(value: LanguageModelInput) -> Any:
            self._wait()
            return answer(value)

        async def arun(value: LanguageModelInput) -> Any:
            await self._await()
            return await asyncio.to_thread(answer, value)

        return RunnableLambda(run, afunc=arun)


_FAKES: dict[str, FakeChatModel] = {}


def register_fake(name: str, model: FakeChatModel) -> FakeChatModel:
    _FAKES[name] = model
    return model


def get_fake(name: str) -> FakeChatModel:
    try:
        return _FAKES[name]
    except KeyError as exc:
        raise LookupError(f"no fake model registered as {name!r}; call register_fake() in the test") from exc


def clear_fakes() -> None:
    _FAKES.clear()


def _to_langchain(messages: list[ModelMessage], instructions: str | None) -> list[BaseMessage]:
    from pydantic_ai.messages import (
        ModelRequest,
        ModelResponse,
        SystemPromptPart,
        TextPart,
        ToolCallPart,
        UserPromptPart,
    )

    out: list[BaseMessage] = [SystemMessage(content=instructions)] if instructions else []
    for m in messages:
        if isinstance(m, ModelRequest):
            for part in m.parts:
                if isinstance(part, SystemPromptPart):
                    out.append(SystemMessage(content=part.content))
                elif isinstance(part, UserPromptPart):
                    content = part.content if isinstance(part.content, str) else str(part.content)
                    out.append(HumanMessage(content=content))
                elif hasattr(part, "model_response"):  # retry / feedback parts
                    out.append(HumanMessage(content=str(part.model_response())))
        elif isinstance(m, ModelResponse):
            texts = [p.content for p in m.parts if isinstance(p, TextPart)]
            texts += [p.args_as_json_str() for p in m.parts if isinstance(p, ToolCallPart)]
            out.append(AIMessage(content="".join(texts)))
    return out


def function_model(
    fake: FakeChatModel, schema: type[BaseModel] | None, model_name: str = "fake"
) -> FunctionModel:
    """A Pydantic AI ``FunctionModel`` answering through ``fake`` (same responder, call log, failures, usage).

    Structured output goes back as a call of the agent's output tool, or as JSON text when the agent uses
    prompted/native output.
    """
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from pydantic_ai.usage import RequestUsage

    async def call(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await fake._await()  # async, so the wait is not a thread: Pydantic AI runs a plain function in a pool
        reply = await asyncio.to_thread(fake.respond, _to_langchain(messages, info.instructions), schema)
        meta: Any = reply.usage_metadata or {}
        usage = RequestUsage(
            input_tokens=int(meta.get("input_tokens") or 0), output_tokens=int(meta.get("output_tokens") or 0)
        )
        part: Any = (
            ToolCallPart(info.output_tools[0].name, reply.text)
            if info.output_tools and schema is not None
            else TextPart(reply.text)
        )
        return ModelResponse(parts=[part], usage=usage, model_name=model_name)

    return FunctionModel(call, model_name=model_name)
