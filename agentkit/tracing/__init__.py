"""Events (run-scoped, for SSE), structured logging and tracing."""

from agentkit.tracing.events import (
    Emitter,
    bind_emitter,
    current_node,
    current_run_id,
    current_trace_id,
    emit,
    node_scope,
    trace_id_scope,
)
from agentkit.tracing.logging import JsonFormatter, safe_extra, setup_logging

__all__ = [
    "Emitter",
    "JsonFormatter",
    "bind_emitter",
    "current_node",
    "current_run_id",
    "current_trace_id",
    "emit",
    "node_scope",
    "safe_extra",
    "setup_logging",
    "trace_id_scope",
]
