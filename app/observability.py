"""Run-scoped events and structured (JSON) logging.

Deep layers (the LLM router, the MCP gateway, graph nodes) call ``emit(type, data)``; whoever runs the
graph binds an emitter with ``bind_emitter`` (the API turns events into SSE). Context variables carry the
emitter and the run/node labels across ``await`` boundaries and into tasks LangGraph spawns.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

Emitter = Callable[[str, dict[str, Any]], None]

_emitter: ContextVar[Emitter | None] = ContextVar("emitter", default=None)
_run_id: ContextVar[str | None] = ContextVar("run_id", default=None)
_node: ContextVar[str | None] = ContextVar("node", default=None)

log = logging.getLogger("offer_copilot")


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


_RESERVED = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}


def safe_extra(data: dict[str, Any]) -> dict[str, Any]:
    """``logging`` raises KeyError for extra keys that clash with LogRecord attributes ("args", "msg",
    "message" ...). Prefix those, so any dict can be logged as structured fields."""
    return {(f"x_{k}" if k in _RESERVED else k): v for k, v in data.items()}


class JsonFormatter(logging.Formatter):
    """One JSON object per line; ``extra={...}`` fields and run/node context are included."""

    _skip = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        run_id, node = _run_id.get(), _node.get()
        if run_id:
            out["run_id"] = run_id
        if node:
            out["node"] = node
        for key, value in record.__dict__.items():
            if key not in self._skip and not key.startswith("_"):
                out[key] = value
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


def setup_logging(level: str = "INFO", as_json: bool = True) -> None:
    handler = logging.StreamHandler(sys.stderr)  # stderr: stdout belongs to MCP stdio transport
    handler.setFormatter(
        JsonFormatter() if as_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "mcp", "anthropic", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
