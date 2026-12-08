"""Anti-corruption layer: the legacy ATS's vocabulary stops here.

The simulated system is a typical early-2000s Polish ATS: upper-case abbreviated field names (``NR_OFERTY``,
``KOD_STATUSU``), status codes instead of words, ``DD.MM.YYYY`` dates, Windows-1250 CSV exports separated by
``;``, empty strings for "no value". Everything past this module speaks the app's schema
(:class:`LegacyApplicationStatus` with an ``ApplicationStatus``), so a change on the legacy side is a change here
only.

Text fields from the ATS (``UWAGI`` — recruiter notes) are third-party content: callers must treat them as
untrusted, exactly like offer text.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.schemas import ApplicationStatus

# legacy code → (app status, human label). Codes the ATS retired still appear in old exports.
STATUS_CODES: dict[str, tuple[ApplicationStatus, str]] = {
    "ZGL": ("sent", "application received"),
    "WER": ("sent", "under screening"),
    "TEL": ("interview", "phone screen"),
    "ROZM": ("interview", "interview"),
    "ROZM2": ("interview", "second interview"),
    "OFER": ("offer", "offer made"),
    "ODRZ": ("rejected", "rejected"),
    "WYC": ("rejected", "withdrawn by the candidate"),
    "ZAMK": ("rejected", "posting closed"),
}

_REF = re.compile(r"^[A-Z0-9][A-Z0-9/_-]{2,39}$")


def shown(value: str) -> str:
    """A legacy value quoted in an error: at most 40 characters (it is third-party data, not a message)."""
    return repr(value[:40] + "…" if len(value) > 40 else value)


class LegacyDataError(ValueError):
    """A legacy record that cannot be mapped; the message says which field and why."""


class LegacyApplicationStatus(BaseModel):
    """One application as the legacy ATS sees it, in the app's terms."""

    model_config = ConfigDict(frozen=True)

    offer_ref: str = Field(description="the employer's offer number, e.g. 'IT/2026/114'")
    status: ApplicationStatus
    status_code: str = Field(description="raw legacy code, kept for audit")
    status_label: str
    position: str | None = None
    updated_on: date | None = None
    recruiter_note: str | None = Field(None, description="untrusted third-party text")
    source: Literal["soap", "csv"]


def blank(value: object) -> str | None:
    """Legacy 'no value': None, empty or whitespace, or the literal placeholders the ATS writes."""
    if value is None:
        return None
    text = str(value).strip()
    return None if text in ("", "-", "BRAK", "NULL", "00.00.0000") else text


def normalize_ref(value: object) -> str:
    ref = blank(value)
    if ref is None:
        raise LegacyDataError("NR_OFERTY is empty")
    ref = ref.upper().replace(" ", "")
    if not _REF.match(ref):
        raise LegacyDataError(f"NR_OFERTY {shown(ref)} is not a valid offer number")
    return ref


def parse_date(value: object) -> date | None:
    """``DD.MM.YYYY`` (export), ``YYYY-MM-DD`` (SOAP) or ``YYYY-MM-DDTHH:MM:SS``; empty → None."""
    text = blank(value)
    if text is None:
        return None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise LegacyDataError(f"DATA_ZMIANY {shown(text)} is not a date (expected DD.MM.YYYY)")


def map_status(code: object) -> tuple[str, ApplicationStatus, str]:
    raw = blank(code)
    if raw is None:
        raise LegacyDataError("KOD_STATUSU is empty")
    key = raw.upper()
    if key not in STATUS_CODES:
        raise LegacyDataError(f"unknown KOD_STATUSU {shown(raw)} (known: {', '.join(sorted(STATUS_CODES))})")
    status, label = STATUS_CODES[key]
    return key, status, label


def to_status(record: Mapping[str, object], source: Literal["soap", "csv"]) -> LegacyApplicationStatus:
    """Map one legacy record (SOAP response fields or a CSV row) to :class:`LegacyApplicationStatus`."""
    code, status, label = map_status(record.get("KOD_STATUSU"))
    note = blank(record.get("UWAGI"))
    return LegacyApplicationStatus(
        offer_ref=normalize_ref(record.get("NR_OFERTY")),
        status=status,
        status_code=code,
        status_label=label,
        position=blank(record.get("STANOWISKO")),
        updated_on=parse_date(record.get("DATA_ZMIANY")),
        recruiter_note=note[:500] if note else None,
        source=source,
    )


def row_hash(item: LegacyApplicationStatus) -> str:
    """Content hash of the mapped record (source excluded): the same data imported twice is a no-op."""
    payload = item.model_dump_json(exclude={"source"})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
