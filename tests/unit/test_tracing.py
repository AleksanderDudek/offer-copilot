"""Tracing: OpenTelemetry spans for run → node → tool / generation, Langfuse attributes, W3C propagation."""

from __future__ import annotations

import base64
import json
import logging
import sys
from collections.abc import Iterator
from typing import Any

import pytest
from mcp.server.lowlevel.server import request_ctx
from mcp.shared.context import RequestContext
from mcp.types import CallToolResult, RequestParams, TextContent
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agentkit.mcp.gateway import MCPToolGateway, _Slot
from agentkit.tracing import (
    JsonFormatter,
    TracingConfig,
    configure_tracing,
    current_otel_ids,
    current_trace_id,
    extracted_context,
    inject_context,
    record_generation,
    span,
    trace_scope,
    trace_url,
)
from mcp_servers.common import logged


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    configure_tracing(TracingConfig(environment="test", release="1.2.3"), exporter=exporter)
    try:
        yield exporter
    finally:
        configure_tracing(TracingConfig())  # back to no-op


def by_name(exporter: InMemorySpanExporter) -> dict[str, ReadableSpan]:
    return {s.name: s for s in exporter.get_finished_spans()}


def test_config_from_env_picks_the_exporter() -> None:
    assert TracingConfig.from_env({}).exporter == "none"
    lf = TracingConfig.from_env({"LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"})
    endpoint, headers = lf.exporter_endpoint() or ("", {})
    assert lf.exporter == "langfuse" and endpoint == "https://cloud.langfuse.com/api/public/otel/v1/traces"
    assert headers["Authorization"] == "Basic " + base64.b64encode(b"pk:sk").decode()
    otlp = TracingConfig.from_env(
        {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://jaeger:4318/", "OTEL_EXPORTER_OTLP_HEADERS": "a=1, b = 2"}
    )
    assert otlp.exporter == "otlp" and otlp.exporter_endpoint() == (
        "http://jaeger:4318/v1/traces",
        {"a": "1", "b": "2"},
    )
    assert TracingConfig.from_env({"TRACING_EXPORTER": "console"}).exporter_endpoint() is None
    with pytest.raises(ValueError):
        TracingConfig.from_env({"TRACING_EXPORTER": "zipkin"})
    with pytest.raises(ValueError, match="LANGFUSE_PUBLIC_KEY"):
        TracingConfig.from_env({"TRACING_EXPORTER": "langfuse"}).exporter_endpoint()


def test_trace_url() -> None:
    lf = TracingConfig(
        exporter="langfuse", langfuse_base_url="http://localhost:3000", langfuse_project_id="offer-copilot"
    )
    assert trace_url("abc", lf) == "http://localhost:3000/project/offer-copilot/traces/abc"
    assert trace_url("abc", TracingConfig(exporter="langfuse")) is None  # no project id, no link
    jaeger = TracingConfig(exporter="otlp", trace_url_template="http://localhost:16686/trace/{trace_id}")
    assert trace_url("abc", jaeger) == "http://localhost:16686/trace/abc"
    assert trace_url(None, jaeger) is None


def test_disabled_tracing_is_a_noop() -> None:
    configure_tracing(TracingConfig())
    with trace_scope("run", session_id="r1"), span("node:x"):
        assert current_otel_ids() is None
    record_generation(
        task="t", provider="fake", model="m", input_tokens=1, output_tokens=1, cost_usd=0, latency_ms=1
    )


def test_run_node_tool_generation_hierarchy(spans: InMemorySpanExporter) -> None:
    with trace_scope(
        "run", session_id="run-1", tags=["run", "profile:default"], metadata={"run_id": "run-1"}
    ):
        with span("node:offer_analyst", kind="agent"), span("tool:offers.fetch_offer", kind="tool"):
            pass
        with span("node:writer", kind="agent"):
            record_generation(
                task="writing",
                provider="anthropic",
                model="claude-sonnet-5-5",
                input_tokens=1200,
                output_tokens=300,
                cache_read_tokens=1000,
                cost_usd=0.0123,
                latency_ms=1500,
                prompts=["writing@v2", "review@v1"],
            )
    got = by_name(spans)
    assert set(got) == {"run", "node:offer_analyst", "tool:offers.fetch_offer", "node:writer", "llm:writing"}
    root = got["run"]
    assert root.parent is None
    trace_ids = {s.context.trace_id for s in got.values()}
    assert len(trace_ids) == 1
    assert got["tool:offers.fetch_offer"].parent.span_id == got["node:offer_analyst"].context.span_id  # type: ignore[union-attr]
    gen = got["llm:writing"]
    assert gen.parent.span_id == got["node:writer"].context.span_id  # type: ignore[union-attr]
    a = gen.attributes or {}
    assert a["langfuse.observation.type"] == "generation"
    assert a["langfuse.observation.model.name"] == "claude-sonnet-5-5"
    assert json.loads(str(a["langfuse.observation.usage_details"]))["cache_read_input_tokens"] == 1000
    assert json.loads(str(a["langfuse.observation.usage_details"]))["input"] == 200
    assert json.loads(str(a["langfuse.observation.cost_details"])) == {"total": 0.0123}
    assert (a["langfuse.observation.prompt.name"], a["langfuse.observation.prompt.version"]) == ("writing", 2)
    assert a["langfuse.observation.metadata.prompts"] == "writing@v2,review@v1"
    assert gen.end_time is not None and gen.start_time is not None
    assert gen.end_time - gen.start_time == 1500 * 1_000_000
    # trace-level attributes are on every span (Langfuse filters per observation)
    for s in got.values():
        attrs = s.attributes or {}
        assert attrs["langfuse.session.id"] == "run-1"
        assert tuple(attrs["langfuse.trace.tags"]) == ("run", "profile:default")  # type: ignore[arg-type]
        assert attrs["langfuse.trace.metadata.run_id"] == "run-1"
    assert (root.attributes or {})["langfuse.release"] == "1.2.3"
    assert root.resource.attributes["service.name"] == "offer-copilot"


def test_failed_generation_and_exception_are_marked(spans: InMemorySpanExporter) -> None:
    with trace_scope("run", session_id="r"):
        record_generation(
            task="review",
            provider="openai",
            model="gpt-x",
            input_tokens=10,
            output_tokens=0,
            cost_usd=0.0,
            latency_ms=5,
            errors=["ValidationError: bad json"],
            ok=False,
        )
        with pytest.raises(RuntimeError), span("node:reviewer", kind="agent"):
            raise RuntimeError("boom")
    got = by_name(spans)
    gen = got["llm:review"]
    assert (gen.attributes or {})["langfuse.observation.level"] == "ERROR"
    assert not gen.status.is_ok
    node = got["node:reviewer"]
    assert not node.status.is_ok and node.events[0].name == "exception"


def test_an_exception_reaches_the_trace_cut_and_without_its_stack(spans: InMemorySpanExporter) -> None:
    offer = "Senior engineer at ACME, Warsaw. " * 40
    with pytest.raises(ValueError), span("node:offer_analyst"):
        raise ValueError(f"could not parse: {offer}")
    (event,) = by_name(spans)["node:offer_analyst"].events
    attrs = dict(event.attributes or {})
    assert set(attrs) == {"exception.type", "exception.message"}  # no exception.stacktrace
    assert attrs["exception.type"] == "ValueError"
    assert len(str(attrs["exception.message"])) == 300
    assert by_name(spans)["node:offer_analyst"].status.description == attrs["exception.message"]


def test_new_trace_scope_detaches_from_the_caller(spans: InMemorySpanExporter) -> None:
    with span("http request"), trace_scope("run", session_id="r"):
        pass
    got = by_name(spans)
    assert got["run"].parent is None
    assert got["run"].context.trace_id != got["http request"].context.trace_id


def test_w3c_propagation_round_trip(spans: InMemorySpanExporter) -> None:
    with trace_scope("run", session_id="r"):
        carrier = inject_context()
        caller = current_otel_ids()
    assert carrier["traceparent"].startswith("00-") and caller is not None
    assert inject_context() == {}  # nothing active
    # "the MCP server process": continues the trace from the carrier
    with extracted_context({**carrier, "progressToken": 3}), span("mcp:offers.fetch_offer", kind="tool"):
        assert current_trace_id() == caller[0]
    server = by_name(spans)["mcp:offers.fetch_offer"]
    assert server.parent is not None and format(server.parent.span_id, "016x") == caller[1]
    with extracted_context(None), extracted_context({"traceparent": 42}):
        assert current_trace_id() is None


def test_logs_carry_the_active_trace_id(spans: InMemorySpanExporter) -> None:
    record = logging.LogRecord("x", logging.INFO, "f", 1, "hello", None, None)
    with trace_scope("run", session_id="r"):
        ids = current_otel_ids()
        line = json.loads(JsonFormatter().format(record))
    assert ids and line["trace_id"] == ids[0]


def test_a_logged_exception_keeps_its_stack_but_not_a_long_message() -> None:
    offer = "Senior engineer at ACME, Warsaw. " * 40

    def parse() -> None:
        try:
            raise KeyError("x")
        except KeyError as inner:
            raise ValueError(f"could not parse: {offer}") from inner

    try:
        parse()
    except ValueError:
        record = logging.LogRecord("x", logging.ERROR, "f", 1, "run failed", None, sys.exc_info())
    exc = json.loads(JsonFormatter().format(record))["exc"]
    assert "in parse" in exc and "KeyError: 'x'" in exc  # the stack and the cause are kept
    assert offer not in exc and offer[:200] in exc
    assert max(len(line) for line in exc.splitlines()) <= 300


async def test_mcp_tool_continues_the_callers_trace(spans: InMemorySpanExporter) -> None:
    @logged("offers")
    async def fetch_offer(url: str) -> str:
        return url

    with trace_scope("run", session_id="r"):
        carrier = inject_context()
        caller = current_otel_ids()
    ctx: RequestContext[Any, Any, Any] = RequestContext(
        request_id=1, meta=RequestParams.Meta(**carrier), session=None, lifespan_context=None
    )
    token = request_ctx.set(ctx)
    try:
        assert await fetch_offer("https://x") == "https://x"
    finally:
        request_ctx.reset(token)
    server = by_name(spans)["mcp:offers.fetch_offer"]
    assert caller and format(server.context.trace_id, "032x") == caller[0]
    assert (server.attributes or {})["mcp.tool"] == "fetch_offer"


class _FakeSession:
    def __init__(self) -> None:
        self.metas: list[dict[str, Any] | None] = []

    async def call_tool(
        self, name: str, args: dict[str, Any], *, meta: dict[str, Any] | None = None
    ) -> CallToolResult:
        self.metas.append(meta)
        return CallToolResult(content=[TextContent(type="text", text='{"ok": true}')])


async def test_gateway_sends_trace_context_in_meta(spans: InMemorySpanExporter) -> None:
    gw = MCPToolGateway({})
    fake = _FakeSession()
    gw._slots["offers"] = _Slot(session=fake)  # type: ignore[arg-type]
    with trace_scope("run", session_id="r"):
        assert await gw.call("offers", "fetch_offer", {"url": "u"}) == {"ok": True}
    # outside a run the tool call is its own (root) trace
    assert await gw.call("offers", "fetch_offer", {"url": "u"}) == {"ok": True}
    in_run, alone = sorted(
        (s for s in spans.get_finished_spans() if s.name == "tool:offers.fetch_offer"),
        key=lambda s: s.parent is None,
    )
    assert in_run.parent is not None and alone.parent is None
    for sent, sp in zip(fake.metas, (in_run, alone), strict=True):
        assert sent is not None and sent["traceparent"].split("-")[2] == format(sp.context.span_id, "016x")


async def test_langfuse_scores_payload_and_failures() -> None:
    import httpx

    from agentkit.tracing.langfuse import LangfuseScores

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if json.loads(request.content)["name"] == "broken":
            return httpx.Response(500, json={"message": "nope"})
        return httpx.Response(200, json={"id": "score-1"})

    cfg = TracingConfig(
        exporter="langfuse", langfuse_base_url="http://lf", langfuse_public_key="pk", langfuse_secret_key="sk"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scores = LangfuseScores(cfg, client)
        assert (
            await scores.score("human_decision", "approve", data_type="CATEGORICAL", trace_id="t1")
            == "score-1"
        )
        assert await scores.score("broken", 1, data_type="BOOLEAN", session_id="r1") is None
        with pytest.raises(ValueError):
            await scores.score("x", 1, data_type="NUMERIC")
    first = seen[0]
    assert str(first.url) == "http://lf/api/public/scores"
    assert first.headers["authorization"] == "Basic " + base64.b64encode(b"pk:sk").decode()
    assert json.loads(first.content) == {
        "name": "human_decision",
        "value": "approve",
        "dataType": "CATEGORICAL",
        "traceId": "t1",
    }
    assert LangfuseScores.from_config(TracingConfig(exporter="otlp")) is None
    assert isinstance(LangfuseScores.from_config(cfg), LangfuseScores)


def test_uvicorn_logs_go_through_the_same_cut(capsys: pytest.CaptureFixture[str]) -> None:
    """uvicorn installs its own plain handlers before the app starts; after setup_logging its "Exception in ASGI
    application" is a JSON line with the message cut like any other."""
    from agentkit.tracing import setup_logging

    root, own = logging.getLogger(), logging.getLogger("uvicorn.error")
    saved = (root.handlers[:], root.level, own.handlers[:], own.propagate)
    own.handlers[:] = [logging.StreamHandler(sys.stderr)]  # what uvicorn's dictConfig leaves
    own.propagate = False
    try:
        setup_logging("INFO", as_json=True)
        try:
            raise ValueError("response body: " + "Senior engineer at ACME, Warsaw. " * 40)
        except ValueError:
            own.error("Exception in ASGI application", exc_info=True)
    finally:
        root.handlers[:], level, own.handlers[:], own.propagate = saved[0], saved[1], saved[2], saved[3]
        root.setLevel(level)
    lines = [ln for ln in capsys.readouterr().err.splitlines() if ln]
    assert len(lines) == 1, lines  # one JSON line, not a plain traceback as well
    line = json.loads(lines[0])
    assert line["logger"] == "uvicorn.error" and line["msg"] == "Exception in ASGI application"
    assert max(len(x) for x in line["exc"].splitlines()) <= 300
