"""FastAPI application factory and lifespan.

Startup: settings → JSON logging → tracing → migrations → DB pool → Postgres checkpointer → validate model
config (invalid config stops the app before any run) → MCP sessions → graph → run manager.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from opentelemetry.sdk.trace.export import SpanExporter

from agentkit.llm.capabilities import assert_valid
from agentkit.llm.config import get_models_config
from agentkit.llm.registry import resolve_profile
from agentkit.tracing import TracingConfig, configure_tracing, safe_extra, setup_logging, shutdown_tracing
from app.api.routes import STATIC, router
from app.api.runs import RunManager
from app.config import Settings, get_settings
from app.db import apply_migrations, create_pool
from app.graph.builder import build_graph
from app.graph.checkpoint import make_serde
from app.guardrails import get_guardrails_config
from app.guardrails.pii import presidio_names
from app.mcp_client import MCPToolGateway, ToolGateway, connections_from_settings

log = logging.getLogger(__name__)


@dataclass
class Overrides:
    """Test hooks: replace the tool gateway (e.g. a fake), the MCP subprocess environment or the span exporter."""

    tools: ToolGateway | None = None
    mcp_env: dict[str, str] | None = None
    tracing: TracingConfig | None = None
    span_exporter: SpanExporter | None = None


def create_app(settings: Settings | None = None, overrides: Overrides | None = None) -> FastAPI:
    settings = settings or get_settings()
    overrides = overrides or Overrides()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        setup_logging(settings.log_level, settings.log_json)
        tracing = configure_tracing(overrides.tracing, exporter=overrides.span_exporter)
        warnings = assert_valid(get_models_config(), profile=resolve_profile(None))
        for w in warnings:
            log.warning("model config", extra=safe_extra(w.as_dict()))
        pii = get_guardrails_config().pii
        if pii.enabled and pii.engine == "presidio":  # load the NER model now, not inside the first run
            await asyncio.to_thread(presidio_names, pii.presidio)
        if settings.apply_migrations:
            await apply_migrations(settings.database_url)
        pool = await create_pool(settings.database_url)
        checkpointer = AsyncPostgresSaver(pool, serde=make_serde())
        await checkpointer.setup()
        gateway: Any = overrides.tools
        own_gateway = gateway is None
        if own_gateway:
            gateway = MCPToolGateway(connections_from_settings(settings, overrides.mcp_env))
            await gateway.start()
        graph = build_graph(checkpointer)
        runs = RunManager(pool, graph, gateway, settings)
        recovered = await runs.recover()
        if recovered:
            log.warning("marked interrupted runs as failed", extra={"runs": recovered})
        app.state.settings, app.state.pool, app.state.tools = settings, pool, gateway
        app.state.graph, app.state.runs, app.state.admin_job = graph, runs, {}
        log.info(
            "offer copilot ready",
            extra={"mcp_transport": settings.mcp_transport, "tracing": tracing.exporter},
        )
        try:
            yield
        finally:
            await runs.shutdown()
            if own_gateway:
                await gateway.close()
            await pool.close()
            shutdown_tracing()

    app = FastAPI(
        title="Offer Copilot",
        version="0.1.0",
        description="Multi-agent job-offer copilot: offer analysis, GraphRAG matching, tailored CV, human approval.",
        lifespan=lifespan,
    )
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def app_factory() -> FastAPI:
    """``uvicorn app.main:app_factory --factory``."""
    return create_app()


def __getattr__(name: str) -> Any:  # ``uvicorn app.main:app`` without building the app at import time
    if name == "app":
        return create_app()
    raise AttributeError(name)
