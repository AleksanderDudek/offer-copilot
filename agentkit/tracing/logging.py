"""Structured (JSON) logging with run/node context from :mod:`agentkit.tracing.events`."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from agentkit.tracing.events import current_node, current_run_id, current_trace_id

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
        JsonFormatter() if as_json else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpcore", "mcp", "anthropic", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
