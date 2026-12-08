"""The candidate's profile: documents, deletion, re-index progress."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, UploadFile

from app.api.deps import Guard, Profile, SettingsDep
from app.api.routes.uploads import read_capped

router = APIRouter(tags=["profile"], dependencies=[Guard])


@router.get("/profile/documents")
async def list_documents(profile: Profile) -> dict[str, Any]:
    """Indexed documents (type, chunks, last update), whether the demo profile is in use, and re-index progress."""
    return await profile.documents()


@router.post("/profile/documents", status_code=202)
async def add_document(
    file: UploadFile,
    profile: Profile,
    settings: SettingsDep,
    replace: bool = Query(default=False, description="overwrite a document with the same name"),
) -> dict[str, Any]:
    """Add a CV, project list or notes (MD, TXT, PDF, DOCX) to your profile; a re-index starts."""
    data = await read_capped(file, settings.upload_max_bytes)
    return await profile.add_document(file.filename or "document", data, replace=replace)


@router.delete("/profile/documents/{doc_id}", status_code=202)
async def delete_document(doc_id: str, profile: Profile) -> dict[str, Any]:
    return await profile.delete_document(doc_id)


@router.delete("/profile", status_code=202)
async def delete_profile(profile: Profile) -> dict[str, Any]:
    """Delete every profile document and everything derived from it (chunks, embeddings, knowledge graph)."""
    return await profile.delete_profile()


@router.get("/profile/rebuild")
async def rebuild_progress(profile: Profile) -> dict[str, Any]:
    return profile.progress
