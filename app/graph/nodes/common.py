"""Helpers shared by graph nodes: tracing, user-facing errors, run options."""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Callable
from typing import Any, Protocol

from langgraph.runtime import Runtime

from agentkit.tracing import emit, node_scope, span
from app.graph.state import GraphContext, OfferState

log = logging.getLogger(__name__)


class Node(Protocol):
    async def __call__(self, state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]: ...


class UserFacingError(RuntimeError):
    """An expected failure the user can act on (bad URL, not a job offer ...). Ends the run cleanly."""


def traced(name: str) -> Callable[[Node], Node]:
    """Emit node_started / node_finished, label logs and events with the node, turn expected failures
    into ``{"error": ...}`` (the router then ends the run) and record per-node cost."""

    def deco(fn: Node) -> Node:
        @functools.wraps(fn)
        async def wrapper(state: OfferState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
            with node_scope(name), span(f"node:{name}", kind="agent", attributes={"node": name}) as sp:
                emit("node_started", {"node": name})
                started = time.monotonic()
                try:
                    update = await fn(state, runtime)
                except UserFacingError as exc:
                    # Expected, actionable problems end the run cleanly. Anything else (tool or transport
                    # errors included) propagates: the run fails *retryably* and keeps its checkpoint.
                    log.warning("node stopped the run", extra={"error": str(exc)})
                    update = {"error": str(exc)}
                cost = sum(u.cost_usd for u in update.get("usage", []))
                sp.set_attribute("cost_usd", round(cost, 6))
                if update.get("error"):
                    sp.set_attribute("langfuse.observation.level", "WARNING")
                    sp.set_attribute("langfuse.observation.status_message", str(update["error"])[:300])
                emit(
                    "node_finished",
                    {
                        "node": name,
                        "ms": int((time.monotonic() - started) * 1000),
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
