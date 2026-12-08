"""Runs: start (URL, text or uploaded file), list, read, stream events, decide, retry, delete, download the CV."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import Estimates, Guard, Runs
from app.services.runs import ResumeRequest, RunRequest

router = APIRouter(tags=["runs"], dependencies=[Guard])


@router.post("/runs", status_code=202)
async def create_run(req: RunRequest, runs: Runs) -> dict[str, str]:
    """Start a run from an offer URL, pasted offer text, or an uploaded file (`file_ref` from `POST /uploads`)."""
    run_id = await runs.create(req)
    return {"run_id": run_id, "events": f"/runs/{run_id}/events"}


class EstimateRequest(BaseModel):
    mode: Literal["full", "quick"] = "full"
    model_profile: str | None = None
    model_overrides: dict[str, str] = Field(default_factory=dict)


@router.post("/runs/estimate")
async def estimate_run(req: EstimateRequest, estimates: Estimates) -> dict[str, Any]:
    """Expected cost (low / expected / high, USD) and duration of a run for a mode and model profile, per task with
    the model it would use — from recent runs when there are enough, from `config/cost_model.yaml` before that."""
    return await estimates.estimate(req.mode, req.model_profile, req.model_overrides)


@router.get("/runs")
async def list_runs(runs: Runs, limit: int = Query(default=30, ge=1, le=200)) -> list[dict[str, Any]]:
    return await runs.list(limit)


@router.get("/runs/{run_id}")
async def get_run(run_id: str, runs: Runs) -> dict[str, Any]:
    return await runs.get(run_id)


@router.delete("/runs/{run_id}", status_code=204)
async def delete_run(run_id: str, runs: Runs) -> Response:
    """Delete a run with its events, checkpoints and uploaded offer file (one content-free audit row stays)."""
    await runs.delete(run_id)
    return Response(status_code=204)


@router.get("/runs/{run_id}/events")
async def run_events(
    run_id: str,
    request: Request,
    runs: Runs,
    after: int = Query(default=0, ge=0),
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Server-sent events. Replays events after ``after`` (or ``Last-Event-ID``), then follows the run until it
    comes to rest (awaiting triage or approval / done / error). Open a new stream after resuming. ``draft_delta``
    (the draft as the writer produces it) is live-only: it has no id and is not replayed."""
    start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
    await runs.get_row(run_id)  # 404 before the stream starts

    async def stream() -> AsyncIterator[str]:
        yield "retry: 3000\n\n"
        async for event in runs.events(run_id, start):
            if await request.is_disconnected():
                return
            if event["type"] == "ping":
                yield ": ping\n\n"
                continue
            seq = event["seq"]
            body = (
                {"seq": seq, "ts": event["ts"], **event["data"]}
                if seq is not None
                else {"ts": event["ts"], **event["data"]}
            )
            data = json.dumps(body, ensure_ascii=False, default=str)
            # live-only events (draft_delta) have no id: Last-Event-ID stays on the last stored event
            head = f"id: {seq}\n" if seq is not None else ""
            yield f"{head}event: {event['type']}\ndata: {data}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/runs/{run_id}/resume", status_code=202)
async def resume_run(run_id: str, req: ResumeRequest, runs: Runs) -> dict[str, str]:
    await runs.resume(run_id, req)
    return {"run_id": run_id, "events": f"/runs/{run_id}/events"}


@router.post("/runs/{run_id}/retry", status_code=202)
async def retry_run(run_id: str, runs: Runs) -> dict[str, str]:
    await runs.retry(run_id)
    return {"run_id": run_id, "events": f"/runs/{run_id}/events"}


@router.get("/runs/{run_id}/cv.md")
async def download_cv(run_id: str, runs: Runs) -> PlainTextResponse:
    run = await runs.get(run_id)
    if not run.get("draft"):
        raise HTTPException(404, "this run has no draft yet")
    title = (run.get("offer") or {}).get("title") or "offer"
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "offer"
    return PlainTextResponse(
        run["draft"]["cv_markdown"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="cv-{slug}.md"'},
    )
