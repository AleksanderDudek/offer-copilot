"""FastAPI application factory."""

from __future__ import annotations

from fastapi import FastAPI, Query

from app.api.models_view import models_view


def create_app() -> FastAPI:
    app = FastAPI(title="Offer Copilot", version="0.1.0")

    @app.get("/models")
    async def get_models(profile: str | None = Query(default=None)) -> dict[str, object]:
        return models_view(profile)

    return app


app = create_app()
