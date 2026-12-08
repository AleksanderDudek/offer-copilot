"""Applications (the tracker): read and update through the tracker MCP server, which owns the table and writes
the audit trail. REST and GraphQL both call this."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.audit import current_principal
from app.mcp_client import ToolCallError, ToolGateway
from app.models.schemas import ApplicationStatus
from app.services.errors import NotFoundError, UpstreamError


class StatusUpdate(BaseModel):
    status: ApplicationStatus
    note: str = Field(default="", max_length=1000)


class ApplicationService:
    def __init__(self, tools: ToolGateway) -> None:
        self.tools = tools

    async def _call(self, tool: str, args: dict[str, Any]) -> Any:
        try:
            return await self.tools.call("tracker", tool, args)
        except ToolCallError as exc:
            if "no application" in exc.message:
                raise NotFoundError(exc.message) from exc
            raise UpstreamError(f"the tracker failed: {exc.message}") from exc

    async def list(self, status: ApplicationStatus | None = None, limit: int = 200) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = await self._call(
            "list_applications", {"status": status, "limit": limit}
        )
        return result

    async def get(self, application_id: str) -> dict[str, Any]:
        result: dict[str, Any] = await self._call("get_application", {"application_id": application_id})
        return result

    async def update_status(
        self, application_id: str, status: ApplicationStatus, note: str = ""
    ) -> dict[str, Any]:
        result: dict[str, Any] = await self._call(
            "update_status",
            {
                "application_id": application_id,
                "status": status,
                "note": note,
                "actor": "user",
                "principal": current_principal.get(),
            },
        )
        return result
