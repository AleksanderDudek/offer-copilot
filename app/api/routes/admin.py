"""Operator endpoints, protected by ``ADMIN_TOKEN`` (not API keys: admin calls can spend tokens and delete data)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query

from app.api.deps import Profile, Retention, require_admin

router = APIRouter(tags=["admin"], dependencies=[Depends(require_admin)])

ExtractorQuery = Query(default="auto", description="auto = LLM extractor when a key is set, rules otherwise")


@router.post("/admin/rebuild-index", status_code=202)
async def rebuild_index(
    profile: Profile, extractor: Literal["auto", "llm", "rules"] = ExtractorQuery
) -> dict[str, Any]:
    """Re-ingest the profile and rebuild the knowledge graph in the background (progress: GET on the same path)."""
    return {"progress": profile.rebuild(extractor), "status_url": "/admin/rebuild-index"}


@router.get("/admin/rebuild-index")
async def rebuild_index_status(profile: Profile) -> dict[str, Any]:
    return profile.progress


@router.post("/admin/rebuild-graph", status_code=202, deprecated=True)
async def rebuild_graph(
    profile: Profile, extractor: Literal["auto", "llm", "rules"] = ExtractorQuery
) -> dict[str, Any]:
    """Deprecated alias of `POST /admin/rebuild-index`."""
    return await rebuild_index(profile, extractor)


@router.get("/admin/rebuild-graph", deprecated=True)
async def rebuild_graph_status(profile: Profile) -> dict[str, Any]:
    return profile.progress


@router.post("/admin/retention")
async def run_retention(retention: Retention) -> dict[str, Any]:
    """Run the retention sweep now (finished runs, audit rows, unused offer uploads); returns what was deleted."""
    return await retention.sweep()
