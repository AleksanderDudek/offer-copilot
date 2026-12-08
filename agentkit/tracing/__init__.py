"""Events (run-scoped, for SSE), structured logging and tracing (OpenTelemetry → Langfuse / any OTLP backend)."""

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
from agentkit.tracing.tracer import (
    TracingConfig,
    configure_tracing,
    current_otel_ids,
    extracted_context,
    inject_context,
    record_generation,
    shutdown_tracing,
    span,
    trace_scope,
    trace_url,
    tracing_config,
    tracing_enabled,
)

__all__ = [
    "Emitter",
    "JsonFormatter",
    "TracingConfig",
    "bind_emitter",
    "configure_tracing",
    "current_node",
    "current_otel_ids",
    "current_run_id",
    "current_trace_id",
    "emit",
    "extracted_context",
    "inject_context",
    "node_scope",
    "record_generation",
    "safe_extra",
    "setup_logging",
    "shutdown_tracing",
    "span",
    "trace_id_scope",
    "trace_scope",
    "trace_url",
    "tracing_config",
    "tracing_enabled",
]
