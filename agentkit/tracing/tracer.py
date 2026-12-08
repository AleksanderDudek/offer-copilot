"""Vendor-neutral tracing on OpenTelemetry: run → node → tool / LLM generation, one trace end to end.

Langfuse ingests OTLP natively (``<base>/api/public/otel``) and maps ``langfuse.*`` span attributes to its data
model (observation type, model, token usage, cost, prompt, session, tags). So "Langfuse" here is an OTLP exporter
with Langfuse's endpoint and Basic auth plus those attributes, and every other OTLP backend (Jaeger, Tempo,
Honeycomb, Azure Monitor via the collector) works through the same code. See ADR 0008.

Configuration (env, read by :meth:`TracingConfig.from_env`)::

    TRACING_EXPORTER      none | console | otlp | langfuse   (default: langfuse when its keys are set,
                                                              otlp when an OTLP endpoint is set, else none)
    LANGFUSE_BASE_URL     default https://cloud.langfuse.com;  LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY
    LANGFUSE_PROJECT_ID   enables trace links (``trace_url``)
    OTEL_EXPORTER_OTLP_TRACES_ENDPOINT or OTEL_EXPORTER_OTLP_ENDPOINT (+ OTEL_EXPORTER_OTLP_HEADERS)
    TRACE_URL_TEMPLATE    e.g. http://localhost:16686/trace/{trace_id}  (Jaeger UI)
    OTEL_SERVICE_NAME, APP_ENV, APP_RELEASE

The provider is owned by this module (the global OpenTelemetry provider is left alone), so tests can install
an in-memory exporter and processes can reconfigure without the set-once warning.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.trace import Span, Status, StatusCode, format_span_id, format_trace_id
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from agentkit.tracing.logging import EXCEPTION_CHARS, exception_summary

ExporterName = Literal["none", "console", "otlp", "langfuse"]
# Langfuse observation types (rendered differently in its UI); plain OTLP backends just see an attribute.
ObservationType = Literal["span", "agent", "tool", "generation", "retriever", "guardrail", "event"]
AttrValue = str | bool | int | float | Sequence[str]

TRACER_NAME = "agentkit"
_PROPAGATOR = TraceContextTextMapPropagator()


@dataclass(frozen=True)
class TracingConfig:
    exporter: ExporterName = "none"
    service_name: str = "offer-copilot"
    environment: str = "development"
    release: str | None = None
    otlp_endpoint: str | None = None
    otlp_headers: dict[str, str] = field(default_factory=dict)
    langfuse_base_url: str = "https://cloud.langfuse.com"
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_project_id: str | None = None
    trace_url_template: str | None = None

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, service_name: str | None = None
    ) -> TracingConfig:
        e = os.environ if env is None else env
        pk, sk = e.get("LANGFUSE_PUBLIC_KEY") or None, e.get("LANGFUSE_SECRET_KEY") or None
        endpoint = e.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or None
        if not endpoint and e.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
            endpoint = e["OTEL_EXPORTER_OTLP_ENDPOINT"].rstrip("/") + "/v1/traces"
        chosen = (e.get("TRACING_EXPORTER") or "").strip().lower()
        if not chosen:
            chosen = "langfuse" if pk and sk else "otlp" if endpoint else "none"
        if chosen not in ("none", "console", "otlp", "langfuse"):
            raise ValueError(f"TRACING_EXPORTER must be none, console, otlp or langfuse, not {chosen!r}")
        return cls(
            exporter=chosen,  # type: ignore[arg-type]
            service_name=service_name or e.get("OTEL_SERVICE_NAME") or "offer-copilot",
            environment=e.get("APP_ENV") or "development",
            release=e.get("APP_RELEASE") or None,
            otlp_endpoint=endpoint,
            otlp_headers=_parse_headers(e.get("OTEL_EXPORTER_OTLP_HEADERS", "")),
            langfuse_base_url=(
                e.get("LANGFUSE_BASE_URL") or e.get("LANGFUSE_HOST") or "https://cloud.langfuse.com"
            ).rstrip("/"),
            langfuse_public_key=pk,
            langfuse_secret_key=sk,
            langfuse_project_id=e.get("LANGFUSE_PROJECT_ID") or None,
            trace_url_template=e.get("TRACE_URL_TEMPLATE") or None,
        )

    def exporter_endpoint(self) -> tuple[str, dict[str, str]] | None:
        """(endpoint, headers) for the OTLP/HTTP exporter, or None when nothing is exported over OTLP."""
        if self.exporter == "langfuse":
            if not (self.langfuse_public_key and self.langfuse_secret_key):
                raise ValueError(
                    "TRACING_EXPORTER=langfuse needs LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY"
                )
            token = base64.b64encode(
                f"{self.langfuse_public_key}:{self.langfuse_secret_key}".encode()
            ).decode()
            return f"{self.langfuse_base_url}/api/public/otel/v1/traces", {"Authorization": f"Basic {token}"}
        if self.exporter == "otlp":
            if not self.otlp_endpoint:
                raise ValueError("TRACING_EXPORTER=otlp needs OTEL_EXPORTER_OTLP_(TRACES_)ENDPOINT")
            return self.otlp_endpoint, dict(self.otlp_headers)
        return None


def _parse_headers(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in raw.split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    return out


@dataclass
class _State:
    provider: TracerProvider | None = None
    config: TracingConfig = field(default_factory=TracingConfig)


_state = _State()
# Trace-level attributes (session, tags, metadata) copied onto every span of the trace: Langfuse filters and
# aggregates per observation, so they must not live on the root span only.
_trace_attrs: ContextVar[dict[str, AttrValue] | None] = ContextVar("trace_attrs", default=None)


def configure_tracing(
    config: TracingConfig | None = None, *, exporter: SpanExporter | None = None
) -> TracingConfig:
    """Install (or replace) this process's tracer provider. ``exporter`` overrides the configured one (tests).

    Returns the effective config. With exporter ``none`` and no override, tracing is a no-op.
    """
    cfg = config or TracingConfig.from_env()
    shutdown_tracing()
    _state.config = cfg
    if exporter is None:
        if cfg.exporter == "none":
            return cfg
        if cfg.exporter == "console":
            exporter = ConsoleSpanExporter(out=sys.stderr)  # stdout belongs to MCP stdio
        else:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            target = cfg.exporter_endpoint()
            assert target is not None
            exporter = OTLPSpanExporter(endpoint=target[0], headers=target[1], timeout=10)
        processor: Any = BatchSpanProcessor(exporter)
    else:
        processor = SimpleSpanProcessor(exporter)
    attrs: dict[str, str] = {"service.name": cfg.service_name, "deployment.environment": cfg.environment}
    if cfg.release:
        attrs["service.version"] = cfg.release
    provider = TracerProvider(resource=Resource.create(attrs))
    provider.add_span_processor(processor)
    _state.provider = provider
    return cfg


def shutdown_tracing() -> None:
    """Flush and drop the provider (call on process exit; idempotent)."""
    if _state.provider is not None:
        _state.provider.shutdown()
    _state.provider = None


def tracing_enabled() -> bool:
    return _state.provider is not None


def _tracer() -> trace.Tracer:
    return _state.provider.get_tracer(TRACER_NAME) if _state.provider else trace.NoOpTracer()


def _merged(kind: ObservationType, attributes: Mapping[str, AttrValue | None] | None) -> dict[str, AttrValue]:
    out: dict[str, AttrValue] = dict(_trace_attrs.get() or {})
    out["langfuse.observation.type"] = kind
    for k, v in (attributes or {}).items():
        if v is not None:
            out[k] = v
    return out


def current_otel_ids() -> tuple[str, str] | None:
    """(trace_id, span_id) of the active span as hex, or None outside a recorded span."""
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return None
    return format_trace_id(ctx.trace_id), format_span_id(ctx.span_id)


@contextmanager
def span(
    name: str, *, kind: ObservationType = "span", attributes: Mapping[str, AttrValue | None] | None = None
) -> Iterator[Span]:
    """A child span of whatever is active. An exception is recorded and re-raised, but only its type and the first
    ``EXCEPTION_CHARS`` characters of its message: the SDK's own recording keeps the whole message and stack
    trace, and a validation error's message can quote an offer or a model's answer."""
    with _tracer().start_as_current_span(
        name, attributes=_merged(kind, attributes), record_exception=False, set_status_on_exception=False
    ) as s:
        try:
            yield s
        except Exception as exc:  # not CancelledError / GeneratorExit: the SDK does not mark those either
            message = exception_summary(exc)
            s.add_event("exception", {"exception.type": type(exc).__name__, "exception.message": message})
            s.set_status(Status(StatusCode.ERROR, message))
            raise


@contextmanager
def trace_scope(
    name: str,
    *,
    session_id: str | None = None,
    user_id: str | None = None,
    tags: Sequence[str] = (),
    metadata: Mapping[str, str | int | float | bool | None] | None = None,
    kind: ObservationType = "agent",
) -> Iterator[Span]:
    """Start a new trace (a root span, detached from any active one) with trace-level attributes."""
    attrs: dict[str, AttrValue] = {
        "langfuse.trace.name": name,
        "langfuse.environment": _state.config.environment,
    }
    if session_id:
        attrs["langfuse.session.id"] = attrs["session.id"] = session_id
    if user_id:
        attrs["langfuse.user.id"] = user_id
    if tags:
        attrs["langfuse.trace.tags"] = list(tags)
    if _state.config.release:
        attrs["langfuse.release"] = _state.config.release
    for k, v in (metadata or {}).items():
        if v is not None:
            attrs[f"langfuse.trace.metadata.{k}"] = v if isinstance(v, (str, bool, int, float)) else str(v)
    token = _trace_attrs.set(attrs)
    detached = otel_context.attach(trace.set_span_in_context(trace.INVALID_SPAN, otel_context.Context()))
    try:
        with span(name, kind=kind) as root:
            yield root
    finally:
        otel_context.detach(detached)
        _trace_attrs.reset(token)


def record_generation(
    *,
    task: str,
    provider: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cost_usd: float,
    latency_ms: int,
    prompts: Sequence[str] = (),
    fallback_index: int = 0,
    errors: Sequence[str] = (),
    ok: bool = True,
) -> None:
    """A finished LLM call as a ``generation`` span that ends now and started ``latency_ms`` ago.

    Recorded after the fact (from the usage record) so every model call — structured, text, agent loop — is
    traced from one place without wrapping each call site.
    """
    if not tracing_enabled():
        return
    end = time.time_ns()
    attrs: dict[str, AttrValue | None] = {
        "langfuse.observation.model.name": model,
        "gen_ai.system": provider,
        "gen_ai.request.model": model,
        "gen_ai.operation.name": "chat",
        "gen_ai.usage.input_tokens": input_tokens,
        "gen_ai.usage.output_tokens": output_tokens,
        "langfuse.observation.usage_details": json.dumps(
            {
                "input": max(0, input_tokens - cache_read_tokens - cache_write_tokens),
                "output": output_tokens,
                "cache_read_input_tokens": cache_read_tokens,
                "cache_creation_input_tokens": cache_write_tokens,
            }
        ),
        "langfuse.observation.cost_details": json.dumps({"total": cost_usd}),
        "langfuse.observation.metadata.task": task,
        "langfuse.observation.metadata.provider": provider,
        "langfuse.observation.metadata.fallback_index": fallback_index,
        "langfuse.observation.metadata.prompts": ",".join(prompts) or None,
    }
    if prompts:
        name, _, version = prompts[0].partition("@")
        attrs["langfuse.observation.prompt.name"] = name
        if m := re.fullmatch(r"v(\d+)", version.split("+", 1)[0]):
            attrs["langfuse.observation.prompt.version"] = int(m.group(1))
    if not ok or errors:
        attrs["langfuse.observation.level"] = "ERROR" if not ok else "WARNING"
        attrs["langfuse.observation.status_message"] = "; ".join(errors)[:EXCEPTION_CHARS] or "failed"
    s = _tracer().start_span(
        f"llm:{task}", attributes=_merged("generation", attrs), start_time=end - latency_ms * 1_000_000
    )
    if not ok:
        s.set_status(Status(StatusCode.ERROR, "; ".join(errors)[:200]))
    s.end(end_time=end)


def inject_context() -> dict[str, str]:
    """W3C ``traceparent``/``tracestate`` of the active span (empty outside a span) — for MCP ``_meta``,
    HTTP headers or queue messages."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier


@contextmanager
def extracted_context(carrier: Mapping[str, Any] | None) -> Iterator[None]:
    """Continue the trace described by a W3C carrier (no-op when it has no valid ``traceparent``)."""
    clean = {
        k: v for k, v in (carrier or {}).items() if k in ("traceparent", "tracestate") and isinstance(v, str)
    }
    if not clean:
        yield
        return
    token = otel_context.attach(_PROPAGATOR.extract(clean))
    try:
        yield
    finally:
        otel_context.detach(token)


def trace_url(trace_id: str | None, config: TracingConfig | None = None) -> str | None:
    """Link to the trace in the configured UI, when one is known."""
    cfg = config or _state.config
    if not trace_id:
        return None
    if cfg.trace_url_template:
        return cfg.trace_url_template.format(trace_id=trace_id)
    if cfg.exporter == "langfuse" and cfg.langfuse_project_id:
        return f"{cfg.langfuse_base_url}/project/{cfg.langfuse_project_id}/traces/{trace_id}"
    return None


def tracing_config() -> TracingConfig:
    return _state.config
