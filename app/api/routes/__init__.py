"""HTTP API, split by area. Every router except ``system.public`` requires the guard (auth + rate limit);
admin routes require ``ADMIN_TOKEN`` instead."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import admin, applications, metrics, profile, runs, system, uploads
from app.api.routes.system import STATIC, knowledge_base_health, web_index

__all__ = ["STATIC", "knowledge_base_health", "router", "web_index"]

router = APIRouter()
for module_router in (
    system.public,
    system.router,
    runs.router,
    uploads.router,
    applications.router,
    profile.router,
    metrics.router,
    admin.router,
):
    router.include_router(module_router)
