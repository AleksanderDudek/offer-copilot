"""Run-scoped events.

Deep layers (the LLM router, the MCP gateway, graph nodes) call ``emit(type, data)``; whoever runs the
graph binds an emitter with ``bind_emitter`` (the API turns events into SSE). Context variables carry the
emitter and the run/node labels across ``await`` boundaries and into tasks LangGraph spawns.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from opentelemetry import trace

Emitter = Callable[[str, dict[str, Any]], None]

_emitter: ContextVar[Emitter | None] = ContextVar("emitter", default=None)
_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)
_node: ContextVar[str | None] = ContextVar("node", default=None)


def emit(event_type: str, data: dict[str, Any] | None = None) -> None:
    payload = dict(data or {})
    node = _node.get()
    if node and "node" not in payload:
        payload["node"] = node
    fn = _emitter.get()
    if fn is not None:
        fn(event_type, payload)


@contextmanager
def bind_emitter(fn: Emitter | None, run_id: str | None = None) -> Iterator[None]:
    t1 = _emitter.set(fn)
    t2 = _run_id.set(run_id)
    try:
        yield
    finally:
        _emitter.reset(t1)
        _run_id.reset(t2)


@contextmanager
def node_scope(name: str) -> Iterator[None]:
    token = _node.set(name)
    try:
        yield
    finally:
        _node.reset(token)


def current_run_id() -> str | None:
    return _run_id.get()


def current_node() -> str | None:
    return _node.get()


def has_emitter() -> bool:
    """Someone is listening (e.g. the API's run manager): worth producing live-only events such as a stream."""
    return _emitter.get() is not None


_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)


@contextmanager
def trace_id_scope(trace_id: str | None) -> Iterator[None]:
    """Label logs with a trace id when no OpenTelemetry span is active (e.g. ids received from elsewhere)."""
    token = _trace_id.set(trace_id)
    try:
        yield
    finally:
        _trace_id.reset(token)


def current_trace_id() -> str | None:
    """The active OpenTelemetry trace (``agentkit.tracing.tracer``), else the one set by ``trace_id_scope``."""
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        return trace.format_trace_id(ctx.trace_id)
    return _trace_id.get()
