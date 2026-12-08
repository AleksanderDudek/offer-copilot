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
    "GuardrailEvent",
)


def allowed_classes() -> list[tuple[str, str]]:
    """(module, name) of every state class where it is defined, plus the ``app.models.schemas`` path
    (checkpoints written before ``UsageRecord`` moved to ``agentkit`` still name it there)."""
    out: list[tuple[str, str]] = []
    for name in STATE_CLASSES:
        cls = getattr(schemas, name)
        for entry in ((cls.__module__, name), ("app.models.schemas", name)):
            if entry not in out:
                out.append(entry)
    return out


def make_serde() -> JsonPlusSerializer:
    return JsonPlusSerializer(allowed_msgpack_modules=allowed_classes())
