"""Structured (JSON) logging with run/node context from :mod:`agentkit.tracing.events`."""

from __future__ import annotations

import json
import logging
import sys
import traceback
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

from agentkit.tracing.events import current_node, current_run_id, current_trace_id

_RESERVED = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}
EXCEPTION_CHARS = 300
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")

ExcInfo = tuple[type[BaseException], BaseException, TracebackType | None] | tuple[None, None, None]


def exception_summary(exc: BaseException) -> str:
    """``Type: message`` cut to ``EXCEPTION_CHARS``: a message can quote an offer or a model's answer."""
    return f"{type(exc).__name__}: {exc}"[:EXCEPTION_CHARS]


def exception_text(exc_info: ExcInfo) -> str:
    """The stack of each exception in the chain (files, lines, functions and their source lines, never values) and
    its summary: what ``logging`` prints, without a message long enough to carry someone's data."""
    exc = exc_info[1]
    parts: list[str] = []
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        parts.append("".join(traceback.format_tb(exc.__traceback__)) + exception_summary(exc))
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n\ncause:\n".join(parts)  # outermost first


def safe_extra(data: dict[str, Any]) -> dict[str, Any]:
    """``logging`` raises KeyError for extra keys that clash with LogRecord attributes ("args", "msg",
    "message" ...). Prefix those, so any dict can be logged as structured fields."""
    return {(f"x_{k}" if k in _RESERVED else k): v for k, v in data.items()}


class PlainFormatter(logging.Formatter):
    """Human-readable lines for local work; exceptions are cut as in :class:`JsonFormatter`."""

    def formatException(self, ei: ExcInfo) -> str:
        return exception_text(ei)


class JsonFormatter(logging.Formatter):
    """One JSON object per line; ``extra={...}`` fields and run/node context are included. An exception is written
    as its stack and a cut message (:func:`exception_text`)."""

    def formatException(self, ei: ExcInfo) -> str:
        return exception_text(ei)

    _skip = frozenset(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        run_id, node, trace_id = current_run_id(), current_node(), current_trace_id()
        if run_id:
            out["run_id"] = run_id
        if node:
            out["node"] = node
        if trace_id:
            out["trace_id"] = trace_id
        for key, value in record.__dict__.items():
            if key not in self._skip and not key.startswith("_"):
                out[key] = value
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str, ensure_ascii=False)


def setup_logging(level: str = "INFO", as_json: bool = True) -> None:
    handler = logging.StreamHandler(sys.stderr)  # stderr: stdout belongs to MCP stdio transport
    handler.setFormatter(
        JsonFormatter() if as_json else PlainFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    # uvicorn configures its own loggers (handlers, propagate=False) before the app is created: route them through
    # this formatter too, or "Exception in ASGI application" goes out whole, as plain text.
    for name in UVICORN_LOGGERS:
        own = logging.getLogger(name)
        own.handlers.clear()
        own.propagate = True
    # azure: the SDK's HTTP policy logs request URLs at INFO, and a blob URL holds the uploaded file's name
    for noisy in ("httpx", "httpcore", "mcp", "anthropic", "openai", "urllib3", "azure"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
