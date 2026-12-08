"""Offer files: ``POST /uploads`` → ``file_ref`` for ``POST /runs``."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, UploadFile

from app.api.deps import Guard, SettingsDep, Uploads
from app.services.errors import PayloadTooLargeError

router = APIRouter(tags=["uploads"], dependencies=[Guard])


async def read_capped(file: UploadFile, max_bytes: int) -> bytes:
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise PayloadTooLargeError(f"{file.filename!r} is larger than {max_bytes // 1_000_000} MB")
    return data


@router.post("/uploads", status_code=201)
async def upload_offer(file: UploadFile, uploads: Uploads, settings: SettingsDep) -> dict[str, Any]:
    """Upload an offer file (PDF, DOCX, MD, TXT or a saved HTML page). The same file twice returns the same
    `file_ref`; start a run with `POST /runs {"file_ref": ...}`."""
    data = await read_capped(file, settings.upload_max_bytes)
    stored = await uploads.save(file.filename or "offer", data, "offer")
    return stored.as_dict()
