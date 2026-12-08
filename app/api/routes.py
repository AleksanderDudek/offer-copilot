"""HTTP API: runs (+SSE), approval, tracker, audit, models, health, admin."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from agentkit.llm.config import ConfigError
from agentkit.llm.embeddings import get_embedder
from app import audit
from app.api.models_view import models_view
from app.api.runs import ResumeRequest, RunConflictError, RunManager, RunNotFoundError, RunRequest
from app.config import ROOT, Settings
from app.mcp_client import MCPToolGateway, ToolCallError
from app.models.schemas import ApplicationStatus
from retrieval.config import get_retrieval_config

log = logging.getLogger(__name__)
router = APIRouter()
STATIC = ROOT / "app" / "api" / "static"


def manager(request: Request) -> RunManager:
    mgr: RunManager = request.app.state.runs
    return mgr


def settings_dep(request: Request) -> Settings:
    s: Settings = request.app.state.settings
    return s


Manager = Annotated[RunManager, Depends(manager)]


@router.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", media_type="text/html")


# ---- runs ------------------------------------------------------------------------------------


@router.post("/runs", status_code=202)
async def create_run(req: RunRequest, mgr: Manager) -> dict[str, str]:
    try:
        run_id = await mgr.create(req)
    except ConfigError as exc:
        raise HTTPException(422, f"model configuration: {exc}") from exc
    return {"run_id": run_id, "events": f"/runs/{run_id}/events"}


@router.get("/runs")
async def list_runs(mgr: Manager, limit: int = Query(default=30, ge=1, le=200)) -> list[dict[str, Any]]:
    return await mgr.list(limit)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, mgr: Manager) -> dict[str, Any]:
    try:
        return await mgr.get(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc


@router.get("/runs/{run_id}/events")
async def run_events(
    run_id: str,
    request: Request,
    mgr: Manager,
    after: int = Query(default=0, ge=0),
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Server-sent events. Replays events after ``after`` (or ``Last-Event-ID``), then follows the run until it
    comes to rest (awaiting_approval / done / error). Open a new stream after resuming."""
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    try:
        await mgr._row(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc

    async def stream() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        async for event in mgr.events(run_id, start):
            if await request.is_disconnected():
                return
            if event["type"] == "ping":
                yield ": ping\n\n"
                continue
            data = json.dumps(
                {"seq": event["seq"], "ts": event["ts"], **event["data"]}, ensure_ascii=False, default=str
            )
            yield f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/resume", status_code=202)
async def resume_run(run_id: str, req: ResumeRequest, mgr: Manager) -> dict[str, str]:
    try:
        await mgr.resume(run_id, req)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    except RunConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"run_id": run_id, "events": f"/runs/{run_id}/events"}


@router.post("/runs/{run_id}/retry", status_code=202)
async def retry_run(run_id: str, mgr: Manager) -> dict[str, str]:
    try:
        await mgr.retry(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    except RunConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"run_id": run_id, "events": f"/runs/{run_id}/events"}


@router.get("/runs/{run_id}/cv.md")
async def download_cv(run_id: str, mgr: Manager) -> PlainTextResponse:
    try:
        run = await mgr.get(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc
    if not run.get("draft"):
        raise HTTPException(404, "this run has no draft yet")
    title = (run.get("offer") or {}).get("title") or "offer"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "offer"
    return PlainTextResponse(
        run["draft"]["cv_markdown"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="cv-{slug}.md"'},
    )


# ---- tracker (through the tracker MCP server) ---------------------------------------------------


class StatusUpdate(BaseModel):
    status: ApplicationStatus
    note: str = ""


@router.get("/applications")
async def list_applications(request: Request, status: ApplicationStatus | None = None) -> Any:
    try:
        return await request.app.state.tools.call(
            "tracker", "list_applications", {"status": status, "limit": 200}
        )
    except ToolCallError as exc:
        raise HTTPException(502, exc.message) from exc


@router.patch("/applications/{application_id}")
async def update_application(application_id: str, body: StatusUpdate, request: Request) -> Any:
    try:
        return await request.app.state.tools.call(
            "tracker",
            "update_status",
            {"application_id": application_id, "status": body.status, "note": body.note, "actor": "user"},
        )
    except ToolCallError as exc:
        raise HTTPException(404 if "no application" in exc.message else 502, exc.message) from exc


@router.get("/audit")
async def list_audit(
    request: Request,
    entity: Literal["application", "run", "profile", "upload"] | None = None,
    entity_id: str | None = None,
    run_id: str | None = None,
    limit: int = Query(50, ge=1, le=500),
) -> list[dict[str, Any]]:
    """Audit trail (newest first): tracker changes and human decisions."""
    return await audit.query(
        request.app.state.pool, entity=entity, entity_id=entity_id, run_id=run_id, limit=limit
    )


# ---- models, health, admin ---------------------------------------------------------------------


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


def require_admin(
    settings: Annotated[Settings, Depends(settings_dep)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    token = settings.admin_token
    if not token:
        raise HTTPException(403, "admin endpoints are disabled (set ADMIN_TOKEN)")
    given = (authorization or "").removeprefix("Bearer ").strip()
    if not secrets.compare_digest(given.encode(), token.encode()):
        raise HTTPException(401, "invalid admin token")


@router.post("/admin/rebuild-graph", status_code=202, dependencies=[Depends(require_admin)])
async def rebuild_graph(
    request: Request, extractor: str = Query(default="auto", pattern="^(auto|llm|rules)$")
) -> dict[str, Any]:
    state = request.app.state
    job = state.admin_job
    if job.get("task") and not job["task"].done():
        raise HTTPException(409, "a rebuild is already running")

    async def run() -> None:
        from kg.build import build_graph
        from retrieval.ingest import ingest_profile

        s: Settings = state.settings
        job.update(status="running", error=None, report=None)
        try:
            ingest = await ingest_profile(state.pool, s.effective_profile_dir, get_embedder())
            build = await build_graph(state.pool, get_embedder(), s.taxonomy_path, extractor=extractor)  # type: ignore[arg-type]
            job.update(status="done", report={"ingest": ingest.as_dict(), "graph": build.as_dict()})
        except Exception as exc:
            log.exception("rebuild failed")
            job.update(status="error", error=repr(exc)[:500])

    job["task"] = asyncio.create_task(run())
    return {"status": "started", "status_url": "/admin/rebuild-graph"}


@router.get("/admin/rebuild-graph", dependencies=[Depends(require_admin)])
async def rebuild_status(request: Request) -> dict[str, Any]:
    job = request.app.state.admin_job
    return {k: v for k, v in job.items() if k != "task"} or {"status": "idle"}
