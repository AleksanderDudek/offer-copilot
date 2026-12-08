import pytest
from pydantic import ValidationError

from app.audit import MAX_STRING_CHARS, AuditEntry


def test_valid_entry() -> None:
    e = AuditEntry(
        actor="user",
        action="run.decision",
        entity="run",
        entity_id="r1",
        details={"action": "approve", "edited_fields": ["cv_markdown"], "feedback_chars": 0, "x": None},
    )
    assert e.details["edited_fields"] == ["cv_markdown"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"actor": "admin"},  # unknown actor
        {"action": "Run Decision"},  # not entity.verb
        {"entity": "offer"},  # unknown entity
        {"details": {"cv": "x" * (MAX_STRING_CHARS + 1)}},  # content, not audit
        {"details": {"nested": {"a": 1}}},  # flat only
        {"details": {f"k{i}": "y" * 150 for i in range(20)}},  # too big overall
    ],
)
def test_rejected_entries(kwargs: dict[str, object]) -> None:
    base: dict[str, object] = {"actor": "user", "action": "run.created", "entity": "run"}
    with pytest.raises(ValidationError):
        AuditEntry(**(base | kwargs))  # type: ignore[arg-type]
