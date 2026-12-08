"""Helpers shared by graph nodes: tracing, user-facing errors, run options."""

from __future__ import annotations

import contextlib
import functools
import logging
import time
from collections.abc import Callable
from typing import Any, Protocol

from langgraph.runtime import Runtime

from agentkit.context import redaction_scope
from agentkit.tracing import emit, node_scope, span
from app.graph.state import GraphContext, OfferState
from app.guardrails import Pseudonymizer, get_guardrails_config, record_events
from app.slo import node_budget_ms

log = logging.getLogger(__name__)


class Node(Protocol):
    async def __call__(self, state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]: ...


class UserFacingError(RuntimeError):
    """An expected failure the user can act on (bad URL, not a job offer ...). Ends the run cleanly.

    ``events`` carries guardrail events that led to it (e.g. a blocked injection) and ``usage`` the model calls
    already paid for (e.g. the guardrail check), so neither is lost."""

    def __init__(self, message: str, events: list[Any] | None = None, usage: list[Any] | None = None) -> None:
        super().__init__(message)
        self.events = events or []
        self.usage = usage or []


def traced(name: str) -> Callable[[Node], Node]:
    """Emit node_started / node_finished, label logs and events with the node, turn expected failures
    into ``{"error": ...}`` (the router then ends the run) and record per-node cost.

    Guardrails: model calls inside the node go through a fresh PII pseudonymiser (``config/guardrails.yaml``,
    ADR 0007), and every ``GuardrailEvent`` the node returns (plus the pseudonymiser's own) is recorded here."""

    def deco(fn: Node) -> Node:
        @functools.wraps(fn)
        async def wrapper(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
            pii = get_guardrails_config().pii
            # contact details in the offer are someone else's in every node, not only inside <untrusted_offer>
            offer_text = state.get("offer_text") or (
                state.get("input", "") if state.get("input_kind") == "text" else ""
            )
            pseudo = Pseudonymizer(pii, foreign_sources=[offer_text]) if pii.enabled else None
            redaction = redaction_scope(pseudo, pii.skip_providers) if pseudo else contextlib.nullcontext()
            with (
                node_scope(name),
                span(f"node:{name}", kind="agent", attributes={"node": name}) as sp,
                redaction,
            ):
                emit("node_started", {"node": name})
                budget_ms = node_budget_ms(
                    name
                )  # before the node runs: a config problem cannot lose its usage
                started = time.monotonic()
                try:
                    update = await fn(state, runtime)
                except UserFacingError as exc:
                    # Expected, actionable problems end the run cleanly. Anything else (tool or transport
                    # errors included) propagates: the run fails *retryably* and keeps its checkpoint.
                    log.warning("node stopped the run", extra={"error": str(exc)})
                    update = {"error": str(exc), "guardrail_events": exc.events}
                    if exc.usage:
                        update["usage"] = exc.usage
                events = list(update.get("guardrail_events") or []) + (pseudo.events(name) if pseudo else [])
                if events:
                    record_events(events)
                    update["guardrail_events"] = events
                    sp.set_attribute("guardrails", len(events))
                else:
                    update.pop("guardrail_events", None)
                cost = sum(u.cost_usd for u in update.get("usage", []))
                sp.set_attribute("cost_usd", round(cost, 6))
                if update.get("error"):
                    sp.set_attribute("langfuse.observation.level", "WARNING")
                    sp.set_attribute("langfuse.observation.status_message", str(update["error"])[:300])
                elapsed_ms = int((time.monotonic() - started) * 1000)
                if budget_ms and elapsed_ms > budget_ms:
                    log.warning(
                        "node over latency budget",
                        extra={"node": name, "ms": elapsed_ms, "budget_ms": budget_ms},
                    )
                    sp.set_attribute("slo.over_budget", True)
                emit(
                    "node_finished",
                    {
                        "node": name,
                        "ms": elapsed_ms,
                        "cost_usd": round(cost, 6),
                        "error": update.get("error"),
                        "summary": summarize(name, update),
                    },
                )
                return update

        return wrapper

    return deco


def summarize(name: str, update: dict[str, Any]) -> dict[str, Any]:
    """Small, UI-friendly digest of a node's output for the event stream."""
    out: dict[str, Any] = {}
    if (offer := update.get("offer")) is not None:
        out["offer"] = {
            "title": offer.title,
            "company": offer.company,
            "required": len(offer.required_skills),
        }
    if (match := update.get("match")) is not None:
        out["match"] = {"overall_score": match.overall_score, "counts": match.counts}
    if (draft := update.get("draft")) is not None:
        out["draft"] = {
            "revision": draft.revision,
            "message_words": draft.message_words,
            "language": draft.language,
        }
    if (review := update.get("review")) is not None:
        out["review"] = {"passed": review.passed, "issues": len(review.issues), "round": review.round}
    for key in ("input_kind", "decision", "application_id"):
        if update.get(key) is not None:
            out[key] = update[key]
    return out


def opt(state: OfferState, key: str, default: Any = None) -> Any:
    return (state.get("options") or {}).get(key, default)


def llm_args(state: OfferState) -> dict[str, Any]:
    """Per-run model selection forwarded to every LLM helper."""
    return {"overrides": state.get("model_overrides") or None, "profile": state.get("model_profile")}
