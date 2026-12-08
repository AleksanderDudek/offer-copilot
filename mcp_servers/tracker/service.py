"""Application tracker: saved applications and their status pipeline."""

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from app.audit import Actor, AuditEntry, record
from app.models.schemas import APPLICATION_STATUSES, Application, ApplicationIn, ApplicationStatus
from kg.taxonomy import norm

_TRACKING = ("utm_", "fbclid", "gclid", "ref", "source")


def normalise_url(url: str) -> str:
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(_TRACKING)]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(sorted(query)), ""))


def fingerprint(app: ApplicationIn) -> str:
    basis = (
        f"url:{normalise_url(app.offer_url)}"
        if app.offer_url
        else f"text:{norm(app.title)}|{norm(app.company or '')}"
    )
    return hashlib.sha256(basis.encode()).hexdigest()[:32]


_COLUMNS = """id::text AS id, run_id, offer_url, offer_fingerprint, title, company, status, match_score, cv_markdown,
              recruiter_message, offer, notes, status_history, created_at, updated_at"""


class TrackerService:
    def __init__(self, pool: AsyncConnectionPool[Any]) -> None:
        self.pool = pool

    async def save(self, app: ApplicationIn, actor: Actor = "agent") -> tuple[Application, bool]:
        """Insert, or update the entry for the same offer. Returns (application, created).

        The audit row is written in the same transaction: no change without a trace, no trace without a change.
        """
        fp = fingerprint(app)
        history = [{"status": app.status, "note": "saved"}]
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                f"""INSERT INTO applications (run_id, offer_url, offer_fingerprint, title, company, status, match_score,
                       cv_markdown, recruiter_message, offer, notes, status_history)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (offer_fingerprint) DO UPDATE SET run_id = EXCLUDED.run_id, title = EXCLUDED.title,
                       company = coalesce(EXCLUDED.company, applications.company),
                       match_score = coalesce(EXCLUDED.match_score, applications.match_score),
                       cv_markdown = EXCLUDED.cv_markdown, recruiter_message = EXCLUDED.recruiter_message,
                       offer = CASE WHEN EXCLUDED.offer = '{{}}'::jsonb THEN applications.offer ELSE EXCLUDED.offer END,
                       updated_at = now(),
                       status_history = applications.status_history || jsonb_build_array(
                         jsonb_build_object('status', applications.status, 'note', 'draft updated', 'at', now()))
                    RETURNING {_COLUMNS}, (xmax = 0) AS created""",
                (
                    app.run_id,
                    app.offer_url,
                    fp,
                    app.title,
                    app.company,
                    app.status,
                    app.match_score,
                    app.cv_markdown,
                    app.recruiter_message,
                    Jsonb(app.offer),
                    app.notes,
                    Jsonb(history),
                ),
            )
            row = await cur.fetchone()
            assert row is not None
            created = bool(row["created"])
            await record(
                conn,
                AuditEntry(
                    actor=actor,
                    action="application.created" if created else "application.updated",
                    entity="application",
                    entity_id=row["id"],
                    run_id=app.run_id,
                    details={
                        "status": row["status"],
                        "match_score": row["match_score"],
                        "has_url": bool(app.offer_url),
                    },
                ),
            )
        return Application.model_validate(row), created

    async def list(self, status: ApplicationStatus | None = None, limit: int = 50) -> list[Application]:
        async with self.pool.connection() as conn:
            if status:
                cur = await conn.execute(
                    f"SELECT {_COLUMNS} FROM applications WHERE status = %s ORDER BY updated_at DESC LIMIT %s",
                    (status, limit),
                )
            else:
                cur = await conn.execute(
                    f"SELECT {_COLUMNS} FROM applications ORDER BY updated_at DESC LIMIT %s", (limit,)
                )
            return [Application.model_validate(r) for r in await cur.fetchall()]

    async def get(self, app_id: str) -> Application | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(f"SELECT {_COLUMNS} FROM applications WHERE id::text = %s", (app_id,))
            row = await cur.fetchone()
        return Application.model_validate(row) if row else None

    async def update_status(
        self, app_id: str, status: str, note: str = "", actor: Actor = "agent", principal: str | None = None
    ) -> Application | None:
        if status not in APPLICATION_STATUSES:
            raise ValueError(f"status must be one of {', '.join(APPLICATION_STATUSES)}")
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "SELECT status FROM applications WHERE id::text = %s FOR UPDATE", (app_id,)
            )
            before = await cur.fetchone()
            if before is None:
                return None
            cur = await conn.execute(
                f"""UPDATE applications SET status = %s, updated_at = now(),
                       notes = CASE WHEN %s = '' THEN notes ELSE trim(both E'\\n' FROM notes || E'\\n' || %s) END,
                       status_history = status_history || jsonb_build_array(
                         jsonb_build_object('status', %s::text, 'note', %s::text, 'at', now()))
                    WHERE id::text = %s RETURNING {_COLUMNS}""",
                (status, note, note, status, note, app_id),
            )
            row = await cur.fetchone()
            assert row is not None
            await record(
                conn,
                AuditEntry(
                    actor=actor,
                    action="application.status_changed",
                    entity="application",
                    entity_id=app_id,
                    run_id=row["run_id"],
                    details={
                        "from": before["status"],
                        "to": status,
                        "note_chars": len(note),
                        **({"principal": principal[:80]} if principal else {}),
                    },
                ),
            )
        return Application.model_validate(row)
