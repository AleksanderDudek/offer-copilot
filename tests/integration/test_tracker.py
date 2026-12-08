from typing import Any

import pytest
from psycopg_pool import AsyncConnectionPool

from app.models.schemas import ApplicationIn
from mcp_servers.tracker.service import TrackerService, fingerprint, normalise_url


def app_in(**kw: Any) -> ApplicationIn:
    base: dict[str, Any] = {
        "title": "Senior AI Engineer",
        "company": "Acme",
        "cv_markdown": "# CV",
        "recruiter_message": "Hi",
    }
    base.update(kw)
    return ApplicationIn(**base)


def test_url_normalisation_and_fingerprint() -> None:
    assert (
        normalise_url("HTTPS://JustJoin.it/job-offer/x/?utm_source=li&b=2&a=1#top")
        == "https://justjoin.it/job-offer/x?a=1&b=2"
    )
    assert fingerprint(app_in(offer_url="https://justjoin.it/x?utm_campaign=1")) == fingerprint(
        app_in(offer_url="https://justjoin.it/x/")
    )
    assert fingerprint(app_in(title="Senior  AI engineer", company="ACME")) == fingerprint(app_in())


async def test_crud_dedupe_and_history(clean_db: AsyncConnectionPool[Any]) -> None:
    svc = TrackerService(clean_db)
    first, created = await svc.save(
        app_in(offer_url="https://justjoin.it/x", match_score=71, offer={"title": "x"})
    )
    assert created and first.status == "draft" and first.match_score == 71
    again, created2 = await svc.save(
        app_in(offer_url="https://justjoin.it/x/?utm_source=a", cv_markdown="# CV v2")
    )
    assert not created2 and again.id == first.id and again.cv_markdown == "# CV v2"
    assert [h["note"] for h in again.status_history] == ["saved", "draft updated"]

    sent = await svc.update_status(first.id, "sent", "applied via JJIT")
    assert sent is not None and sent.status == "sent" and sent.notes == "applied via JJIT"
    assert sent.status_history[-1]["status"] == "sent"
    with pytest.raises(ValueError):
        await svc.update_status(first.id, "ghosted")
    assert await svc.update_status("00000000-0000-0000-0000-000000000000", "sent") is None

    await svc.save(app_in(title="Data Engineer", company="Beta"))
    assert [a.title for a in await svc.list()] == ["Data Engineer", "Senior AI Engineer"]
    assert [a.title for a in await svc.list("sent")] == ["Senior AI Engineer"]
    got = await svc.get(first.id)
    assert got is not None and got.offer == {"title": "x"}


async def test_tracker_tools_schema() -> None:
    from mcp_servers.tracker import server

    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert set(tools) == {"save_application", "list_applications", "get_application", "update_status"}
    assert "draft" in str(tools["update_status"].inputSchema)


async def test_tracker_changes_are_audited(clean_db: AsyncConnectionPool[Any]) -> None:
    from app import audit

    svc = TrackerService(clean_db)
    saved, _ = await svc.save(app_in(run_id="r9", cv_markdown="# Secret CV body"))
    await svc.save(app_in(run_id="r9"), actor="user")
    await svc.update_status(saved.id, "interview", "call on Monday", actor="user")
    assert await svc.update_status("00000000-0000-0000-0000-000000000000", "sent") is None

    trail = await audit.query(clean_db, entity="application", entity_id=saved.id)
    assert [(a["actor"], a["action"]) for a in reversed(trail)] == [
        ("agent", "application.created"),
        ("user", "application.updated"),
        ("user", "application.status_changed"),
    ]
    assert trail[0]["details"] == {"from": "draft", "to": "interview", "note_chars": 14}
    assert all(a["run_id"] == "r9" for a in trail)
    assert "Secret CV" not in str(trail)
