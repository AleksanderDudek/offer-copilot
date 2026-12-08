"""The application tracker (through the tracker MCP server, which writes the audit trail)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.api.deps import Applications, Guard
from app.models.schemas import ApplicationStatus
from app.services.applications import StatusUpdate

router = APIRouter(tags=["applications"], dependencies=[Guard])


@router.get("/applications")
async def list_applications(applications: Applications, status: ApplicationStatus | None = None) -> Any:
    return await applications.list(status)


@router.get("/applications/{application_id}")
async def get_application(application_id: str, applications: Applications) -> Any:
    return await applications.get(application_id)


@router.patch("/applications/{application_id}")
async def update_application(application_id: str, body: StatusUpdate, applications: Applications) -> Any:
    return await applications.update_status(application_id, body.status, body.note)
