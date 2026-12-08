"""Guardrails (docs/spec.md §12): input screening, PII pseudonymisation, output checks.

Every guardrail that fires is a :class:`app.models.schemas.GuardrailEvent`: kept in the run state
(``guardrail_events``), emitted as a ``guardrail_triggered`` event (SSE) and attached to the node span.
Node code returns events in its update; ``app.graph.nodes.common.traced`` records them in one place.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from opentelemetry import trace

from agentkit.tracing import emit
from app.guardrails.config import GuardrailsConfig, get_guardrails_config, load_guardrails_config
from app.guardrails.injection import InjectionReport, Screening, scan, screen_offer
from app.guardrails.pii import Pseudonymizer, foreign_contacts, mask, pii_scope
from app.models.schemas import GuardrailEvent

log = logging.getLogger(__name__)

__all__ = [
    "GuardrailsConfig",
    "InjectionReport",
    "Pseudonymizer",
    "Screening",
    "foreign_contacts",
    "get_guardrails_config",
    "load_guardrails_config",
    "mask",
    "pii_scope",
    "record_events",
    "scan",
    "screen_offer",
]


def record_events(events: Iterable[GuardrailEvent]) -> None:
    sp = trace.get_current_span()
    for e in events:
        data = e.model_dump(mode="json")
        emit("guardrail_triggered", data)
        if sp.is_recording():
            sp.add_event(
                "guardrail",
                {"kind": e.kind, "action": e.action, "count": e.count, "rules": e.rules, "detail": e.detail},
            )
        log.warning("guardrail triggered", extra={"kind": e.kind, "action": e.action, "count": e.count})
