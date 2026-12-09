"""System routes: the UI shell, liveness and readiness (public), health, model configuration, audit trail."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from agentkit.llm.embeddings import get_embedder
from app import audit
from app.api.deps import Guard
from app.api.models_view import models_view
from app.api.web import WebFiles
from app.config import ROOT
from app.mcp_client import MCPToolGateway
from retrieval.config import get_retrieval_config

STATIC = ROOT / "app" / "api" / "static"

public = APIRouter(tags=["system"])
router = APIRouter(tags=["system"], dependencies=[Guard])


@public.get("/", include_in_schema=False)
async def index(request: Request) -> FileResponse:
    """The web UI (``web/``, built; decided at start-up) or, without a build, the bundled single-page UI."""
    web: WebFiles | None = request.app.state.web
    if web is not None:
        return await web.page(web.root / "index.html")
    return FileResponse(STATIC / "index.html", media_type="text/html")


@public.get("/healthz")
async def healthz() -> dict[str, str]:
    """Liveness for probes: the process answers. No data, no dependencies, no authentication."""
    return {"status": "ok"}


@public.get(
    "/readyz",
    responses={200: {"description": "The database answers."}, 503: {"description": "It does not (yet)."}},
)
async def readyz(request: Request) -> JSONResponse:
    """Readiness for probes (specs/014 AC8): 200 when the database answers within ``READYZ_TIMEOUT_S``, 503 otherwise.
    No authentication, so the body says nothing more; ``/health`` (with a key) has the details. Concurrent probes
    share one query and its answer is reused for ``READYZ_CACHE_S`` (``app.api.readiness``)."""
    if not await request.app.state.readiness.check(request.app.state):
        return JSONResponse({"status": "not ready"}, status_code=503)
    return JSONResponse({"status": "ready"})


@router.get("/audit")
async def list_audit(
    request: Request,
    entity: audit.Entity | None = None,
    entity_id: str | None = None,
    run_id: str | None = None,
    limit: int = Query(50, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Audit trail (newest first): tracker changes, human decisions, uploads, deletions, imports."""
    return await audit.query(
        request.app.state.pool, entity=entity, entity_id=entity_id, run_id=run_id, limit=limit
    )


@router.get("/models")
async def get_models(profile: str | None = None) -> dict[str, Any]:
    return models_view(profile)


def knowledge_base_health(stats: dict[str, Any], embedding_model: str) -> dict[str, Any]:
    """Index state vs configuration: a different embedding model or chunking strategy means re-index."""
    strategy = get_retrieval_config().chunking.strategy
    embeddings: dict[str, int] = stats.get("embeddings", {})
    strategies: dict[str, int] = stats.get("chunk_strategies", {})
    out: dict[str, Any] = {
        "entities": stats.get("entities"),
        "relations": stats.get("relations"),
        "communities": stats.get("communities"),
        "chunks": sum(embeddings.values()),
        "embedding_model": embedding_model,
        "chunk_strategy": strategy,
        "reindex_needed": False,
    }
    warnings: list[str] = []
    stale_emb = {m: n for m, n in embeddings.items() if m != embedding_model}
    if stale_emb:
        warnings.append(
            f"{sum(stale_emb.values())} chunks were embedded with another model ({', '.join(sorted(stale_emb))})"
        )
    stale_chunks = {s: n for s, n in strategies.items() if s != strategy}
    if stale_chunks:
        warnings.append(
            f"{sum(stale_chunks.values())} chunks were cut with another chunking strategy "
            f"({', '.join(sorted(stale_chunks))}; configured: {strategy})"
        )
    if warnings:
        out["reindex_needed"] = True
        warnings.append("re-index: POST /admin/rebuild-index (or scripts/ingest.py + scripts/build_graph.py)")
    out["search_index"] = stats.get("search_index")  # ok | behind (Azure AI Search), None on Postgres
    if out["search_index"] == "behind":
        warnings.append(
            "the Azure AI Search index is behind the profile (a sync failed): the next ingest or retention sweep "
            "syncs it; POST /admin/rebuild-index does now"
        )
    if not out["chunks"]:
        warnings.append("the profile is empty: add documents (CV, projects) and re-index")
    elif not stats.get("entities"):
        warnings.append("knowledge graph is empty: run scripts/build_graph.py (or POST /admin/rebuild-index)")
    if warnings:
        out["warning"] = "; ".join(warnings)
    return out


@router.get("/health")
async def health(request: Request) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "ok"}
    try:
        async with request.app.state.pool.connection() as conn:
            await conn.execute("SELECT 1")
        out["database"] = {"ok": True}
    except Exception as exc:
        out["database"] = {"ok": False, "error": repr(exc)[:200]}
    tools = request.app.state.tools
    out["mcp"] = await tools.health() if isinstance(tools, MCPToolGateway) else {"ok": True}
    view = models_view()
    out["models"] = {
        "profile": view["profile"],
        "valid": view.get("valid", False),
        "issues": view.get("issues", []),
    }
    try:
        stats = await tools.call("profile_kb", "kb_stats")
        out["knowledge_base"] = knowledge_base_health(stats, get_embedder().model_id)
    except Exception as exc:
        out["knowledge_base"] = {"ok": False, "error": repr(exc)[:200]}
    healthy = (
        out["database"]["ok"]
        and all(v.get("ok", False) for v in out["mcp"].values() if isinstance(v, dict))
        and out["models"]["valid"]
    )
    out["status"] = "ok" if healthy else "degraded"
    return out
