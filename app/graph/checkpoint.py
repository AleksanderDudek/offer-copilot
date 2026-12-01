"""Checkpoint serializer that explicitly allows this app's state classes (and nothing else)."""

from __future__ import annotations

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from app.models import schemas

STATE_CLASSES = (
    "OfferSpec",
    "Requirement",
    "Salary",
    "Evidence",
    "GraphPath",
    "MatchReport",
    "RequirementMatch",
    "Draft",
    "Review",
    "ReviewIssue",
    "UsageRecord",
)


def make_serde() -> JsonPlusSerializer:
    for name in STATE_CLASSES:
        assert hasattr(schemas, name), name
    return JsonPlusSerializer(
        allowed_msgpack_modules=[("app.models.schemas", name) for name in STATE_CLASSES]
    )
