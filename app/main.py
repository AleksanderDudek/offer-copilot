"""FastAPI application factory and lifespan.

Startup: settings → JSON logging → tracing → migrations → DB pool → Postgres checkpointer → validate model
config (invalid config stops the app before any run) → MCP sessions → graph → services (uploads, runs,
applications, profile, retention). The authenticator and the rate limiter are built with the app (no I/O), so a
request is never served unauthenticated.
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
from agentkit.llm.embeddings import get_embedder
from agentkit.llm.registry import resolve_profile
from agentkit.tracing import TracingConfig, configure_tracing, safe_extra, setup_logging, shutdown_tracing
from app.api.auth import authenticator_from_settings
from app.api.bodylimit import BodyLimit
from app.api.errors import install_error_handlers
from app.api.headers import SecurityHeaders
from app.api.ratelimit import Limiter, MemoryLimiter, RedisLimiter
from app.api.readiness import Readiness
from app.api.routes import STATIC, router
from app.api.web import web_files
from app.config import Settings, get_settings
from app.db import apply_migrations, create_pool
from app.graph.builder import build_graph
from app.graph.checkpoint import make_serde
from app.graphql.router import graphql_router
from app.guardrails import get_guardrails_config
from app.guardrails.pii import presidio_names
from app.mcp_client import MCPToolGateway, ToolGateway, connections_from_settings
from app.services.applications import ApplicationService
from app.services.estimates import EstimateService
from app.services.metrics import MetricsService
from app.services.profile import ProfileService
from app.services.retention import RetentionService
from app.services.runs import RunManager
from app.services.uploads import UploadService
from app.slo import validate_all as validate_slo_configs
from retrieval.backends import ALL_BACKENDS, validate_backends
from retrieval.blobs import make_blob_store

log = logging.getLogger(__name__)


@dataclass
class Overrides:
    """Test hooks: replace the tool gateway (e.g. a fake), the MCP subprocess environment or the span exporter."""

    tools: ToolGateway | None = None
    mcp_env: dict[str, str] | None = None
    tracing: TracingConfig | None = None
    span_exporter: SpanExporter | None = None


def _limiter(settings: Settings) -> tuple[Limiter, Any]:
    """Redis when ``REDIS_URL`` is set (limits shared by every API replica), else per process."""
    if not settings.redis_url:
        return MemoryLimiter(), None
    from redis.asyncio import from_url

    client = from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
    return RedisLimiter(client), client


def create_app(settings: Settings | None = None, overrides: Overrides | None = None) -> FastAPI:
    settings = settings or get_settings()
    overrides = overrides or Overrides()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # a selected Azure backend without its SDK or settings stops the app here, not at the first upload
        # (first: nothing global is set up yet when it does)
        backends = validate_backends(ALL_BACKENDS, blob_store=settings.blob_store)
        setup_logging(settings.log_level, settings.log_json)
        tracing = configure_tracing(overrides.tracing, exporter=overrides.span_exporter)
        validate_slo_configs()  # config/slo.yaml, alerts.yaml, cost_model.yaml: a mistake stops the app here
        log.info("backends", extra={"backends": backends})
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
        store = make_blob_store(settings.blob_store, settings.uploads_dir)
        uploads = UploadService(pool, store, settings.upload_max_bytes)
        runs = RunManager(pool, graph, gateway, settings, uploads=uploads)
        recovered = await runs.recover()
        if recovered:
            log.warning("marked interrupted runs as failed", extra={"runs": recovered})
        profile = ProfileService(pool, settings, lambda: get_embedder(settings.embeddings_model))

        async def resync_search() -> dict[str, Any] | None:
            from retrieval.ingest import resync_search_index_if_behind

            return await resync_search_index_if_behind(pool, get_embedder(settings.embeddings_model))

        retention = RetentionService(pool, checkpointer, uploads, settings, search_resync=resync_search)
        retention.start()
        app.state.pool, app.state.tools, app.state.graph = pool, gateway, graph
        app.state.runs, app.state.uploads, app.state.profile = runs, uploads, profile
        app.state.applications, app.state.retention = ApplicationService(gateway), retention
        app.state.estimates = EstimateService(pool, settings.max_cost_per_run_usd)
        app.state.metrics = MetricsService(pool)
        log.info(
            "offer copilot ready",
            extra={"mcp_transport": settings.mcp_transport, "tracing": tracing.exporter},
        )
        try:
            yield
        finally:
            await retention.close()
            await profile.close()
            await runs.shutdown()
            if own_gateway:
                await gateway.close()
            if redis_client is not None:
                await redis_client.aclose()
            await store.aclose()
            await pool.close()
            shutdown_tracing()

    app = FastAPI(
        title="Offer Copilot",
        version="0.1.0",
        description="Multi-agent job-offer copilot: offer analysis, GraphRAG matching, tailored CV, human approval.",
        lifespan=lifespan,
    )
    limiter, redis_client = _limiter(settings)
    app.state.settings, app.state.limiter = settings, limiter
    app.state.authenticator = authenticator_from_settings(settings)
    app.state.readiness = Readiness(settings.readyz_timeout_s, settings.readyz_cache_s)
    install_error_handlers(app)
    app.add_middleware(
        BodyLimit, upload_paths=("/uploads", "/profile/documents"), upload_max_bytes=settings.upload_max_bytes
    )
    app.add_middleware(SecurityHeaders)  # outermost: error responses of the body limit get the headers too
    app.include_router(router)
    app.include_router(graphql_router(settings, app.state.authenticator))
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    app.state.web = web_files(
        settings.web_dir
    )  # decided once: "/" and the mount agree for the app's lifetime
    if (
        app.state.web is not None
    ):  # last: every API route above wins; page names never equal an API path (ADR 0009)
        app.mount("/", app.state.web, name="web")
    return app


def app_factory() -> FastAPI:
    """``uvicorn app.main:app_factory --factory``."""
    return create_app()


def __getattr__(name: str) -> Any:  # ``uvicorn app.main:app`` without building the app at import time
    if name == "app":
        return create_app()
    raise AttributeError(name)
