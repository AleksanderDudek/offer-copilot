"""MCP server ``tracker``: save_application, list_applications, get_application, update_status.

Run: ``python -m mcp_servers.tracker.server`` (stdio) or ``... --transport http --port 8103``.
"""

from __future__ import annotations

import asyncio

from mcp.server.fastmcp.exceptions import ToolError

from app.audit import Actor
from app.config import get_settings
from app.db import apply_migrations, create_pool
from app.models.schemas import Application, ApplicationIn, ApplicationStatus
from mcp_servers.common import logged, make_server, run
from mcp_servers.tracker.service import TrackerService

mcp = make_server(
    "tracker",
    "Job-application tracker. Saving the same offer again updates the existing entry. "
    "Statuses: draft, sent, interview, rejected, offer.",
)

_svc: TrackerService | None = None
_lock = asyncio.Lock()


async def svc() -> TrackerService:
    global _svc
    async with _lock:
        if _svc is None:
            s = get_settings()
            if s.apply_migrations:
                await apply_migrations(s.database_url)
            _svc = TrackerService(await create_pool(s.database_url, max_size=3))
    return _svc


@mcp.tool()
@logged("tracker")
async def save_application(application: ApplicationIn, actor: Actor = "agent") -> Application:
    """Save an approved application (CV + recruiter message); de-duplicated by offer URL or title+company.

    ``actor``: who asked for the change (recorded in the audit log); agents leave the default.
    """
    app, _created = await (await svc()).save(application, actor)
    return app


@mcp.tool()
@logged("tracker")
async def list_applications(status: ApplicationStatus | None = None, limit: int = 50) -> list[Application]:
    """Applications, most recently updated first, optionally filtered by status."""
    return await (await svc()).list(status, max(1, min(limit, 200)))


@mcp.tool()
@logged("tracker")
async def get_application(application_id: str) -> Application:
    """One application by id."""
    app = await (await svc()).get(application_id)
    if app is None:
        raise ToolError(f"no application {application_id!r}")
    return app


@mcp.tool()
@logged("tracker")
async def update_status(
    application_id: str,
    status: ApplicationStatus,
    note: str = "",
    actor: Actor = "agent",
    principal: str | None = None,
) -> Application:
    """Move an application to draft / sent / interview / rejected / offer (history and audit log are kept).

    ``principal``: the API caller behind a user change (key id or ``local``), recorded in the audit log."""
    app = await (await svc()).update_status(application_id, status, note, actor, principal)
    if app is None:
        raise ToolError(f"no application {application_id!r}")
    return app


if __name__ == "__main__":
    run(mcp, default_port=8103)
