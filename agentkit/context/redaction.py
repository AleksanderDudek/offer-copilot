"""Redaction hook of the model layer: what leaves the process is pseudonymised, what comes back is restored.

The application opens a :func:`redaction_scope` with its own :class:`Redactor` (Offer Copilot: the regex
pseudonymiser in ``app/guardrails/pii.py``). Inside the scope every ``agentkit.llm`` call to a provider that
is not listed in ``skip_providers`` (local models, the customer's own Azure tenant) sends redacted message text
and gets its output restored before the caller sees it. ``agentkit`` itself knows nothing about PII.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from langchain_core.messages import AIMessage, BaseMessage
from pydantic import BaseModel


class Redactor(Protocol):
    def redact(self, text: str) -> str: ...

    def restore(self, text: str, task: str) -> str: ...


@dataclass(frozen=True)
class _Policy:
    redactor: Redactor
    skip_providers: frozenset[str]


_policy: ContextVar[_Policy | None] = ContextVar("redaction_policy", default=None)


@contextmanager
def redaction_scope(redactor: Redactor, skip_providers: Sequence[str] = ()) -> Iterator[Redactor]:
    token = _policy.set(_Policy(redactor, frozenset(skip_providers)))
    try:
        yield redactor
    finally:
        _policy.reset(token)


def active_redactor() -> Redactor | None:
    """The redactor of the scope this code runs in (whatever the provider), or ``None`` outside one."""
    policy = _policy.get()
    return policy.redactor if policy is not None else None


def redactor_for(provider: str) -> Redactor | None:
    """The active redactor when calls to ``provider`` must be redacted, else ``None``."""
    policy = _policy.get()
    if policy is None or provider in policy.skip_providers:
        return None
    return policy.redactor


# Keys that hold identifiers, media or markup flags, never prose: left alone when walking message structures.
_OPAQUE_KEYS = frozenset(
    {"type", "id", "name", "tool_call_id", "index", "cache_control", "source", "image_url", "data"}
)


def _map_strings(value: Any, fn: Callable[[str], str]) -> Any:
    """``fn`` applied to every string in a JSON-like value (dicts, lists), skipping :data:`_OPAQUE_KEYS`."""
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_map_strings(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: v if k in _OPAQUE_KEYS else _map_strings(v, fn) for k, v in value.items()}
    return value


def redact_messages(messages: Sequence[BaseMessage], r: Redactor | None) -> list[BaseMessage]:
    """Redacted copies: message text and content blocks (``text``, ``tool_use`` input, ``tool_result`` content),
    and on assistant messages replayed in a tool loop also the tool-call arguments — restored for the caller
    after the previous turn, they must not travel back to the provider in clear."""
    if r is None:
        return list(messages)
    out: list[BaseMessage] = []
    for m in messages:
        update: dict[str, Any] = {"content": _map_strings(m.content, r.redact)}
        if isinstance(m, AIMessage):
            update["tool_calls"] = [{**c, "args": _map_strings(c["args"], r.redact)} for c in m.tool_calls]
            update["invalid_tool_calls"] = [
                {**c, "args": _map_strings(c.get("args"), r.redact)} for c in m.invalid_tool_calls
            ]
            update["additional_kwargs"] = _map_strings(m.additional_kwargs, r.redact)
        out.append(m.model_copy(update=update))
    return out


def _restore_json(value: Any, r: Redactor, task: str) -> Any:
    if isinstance(value, str):
        return r.restore(value, task)
    if isinstance(value, list):
        return [_restore_json(v, r, task) for v in value]
    if isinstance(value, dict):
        return {k: _restore_json(v, r, task) for k, v in value.items()}
    return value


def restore_value[T](value: T, r: Redactor | None, task: str) -> T:
    """Placeholders in a model's output back to real values (strings, Pydantic models, tool-calling messages)."""
    if r is None:
        return value
    if isinstance(value, str):
        return r.restore(value, task)  # type: ignore[return-value]
    if isinstance(value, AIMessage):
        calls = [{**c, "args": _restore_json(c["args"], r, task)} for c in value.tool_calls]
        content = _restore_json(value.content, r, task)
        return value.model_copy(update={"content": content, "tool_calls": calls})
    if isinstance(value, BaseModel):
        data = _restore_json(value.model_dump(mode="json"), r, task)
        return type(value).model_validate(data)
    return value
