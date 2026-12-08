"""Context budget: estimate tokens, de-duplicate, select the most relevant items within a budget, order them.

Prompts that carry retrieved evidence grow with the profile. Each task has ``context_budget_tokens`` in
``config/models.yaml``; the node subtracts its fixed parts (system prompt, offer, draft) and lets
:func:`select` decide which evidence fits:

1. pinned items first (e.g. evidence the match report cites), then the rest by score;
2. exact and contained duplicates dropped (the same chunk retrieved for two requirements, or a heading-only
   chunk inside a longer one);
3. greedy fill up to the budget;
4. "edge" ordering: the best items at the start *and* the end of the block, the weakest in the middle, because
   models use the middle of a long context least ("lost in the middle", Liu et al. 2023).

Token counts are estimates (characters / 3.5 — conservative for mixed Polish/English text); no tokenizer is
loaded, and the budget is a soft cap, not the provider's hard context limit.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from opentelemetry import trace

CHARS_PER_TOKEN = 3.5
MIN_EVIDENCE_TOKENS = 1500  # never starve the evidence block, even when the fixed parts are large

Order = Literal["edges", "relevance", "original"]

_WS = re.compile(r"\s+")


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def fit_text(text: str, max_tokens: int) -> str:
    """``text`` cut to roughly ``max_tokens`` at a line boundary, with a visible marker when cut."""
    limit = int(max_tokens * CHARS_PER_TOKEN)
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    cut = cut if cut > limit // 2 else limit
    return text[:cut].rstrip() + "\n[…truncated to fit the context budget]"


def remaining(
    budget: int | None, *fixed: str, reserve: int = 0, floor: int = MIN_EVIDENCE_TOKENS
) -> int | None:
    """Tokens left for variable content after the fixed prompt parts; ``None`` when there is no budget."""
    if budget is None:
        return None
    return max(floor, budget - reserve - sum(estimate_tokens(t) for t in fixed))


@dataclass
class ContextItem:
    """One block of context. ``text`` is the content (compared for duplicates); ``header`` is rendered above
    it (a label, a source) and counted in the tokens, but not compared."""

    key: str
    text: str
    score: float = 0.0
    pinned: bool = False
    header: str = ""

    @property
    def rendered(self) -> str:
        return f"{self.header}\n{self.text}" if self.header else self.text

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.rendered)


@dataclass
class Selection:
    items: list[ContextItem]  # in prompt order
    budget: int | None
    tokens: int = 0
    dropped: list[str] = field(default_factory=list)  # did not fit
    duplicates: list[str] = field(default_factory=list)

    @property
    def keys(self) -> list[str]:
        return [i.key for i in self.items]


def _norm(text: str) -> str:
    return _WS.sub(" ", text).strip().casefold()


def dedupe(items: Sequence[ContextItem]) -> tuple[list[ContextItem], list[str]]:
    """Drop exact duplicates and items whose text is contained in another kept item.

    Pinned items win over unpinned ones, then higher score, then longer text; input order breaks ties.
    """
    ranked = sorted(enumerate(items), key=lambda p: (not p[1].pinned, -p[1].score, -len(p[1].text), p[0]))
    kept: list[tuple[int, ContextItem, str]] = []
    dupes: list[str] = []
    for idx, item in ranked:
        n = _norm(item.text)
        if not n or any(n == k or n in k for _, _, k in kept):
            dupes.append(item.key)
            continue
        kept.append((idx, item, n))
    kept.sort(key=lambda t: t[0])
    return [item for _, item, _ in kept], dupes


def edge_order(items: Sequence[ContextItem]) -> list[ContextItem]:
    """Items sorted by relevance → best first and last, weakest in the middle."""
    head: list[ContextItem] = []
    tail: list[ContextItem] = []
    for i, item in enumerate(items):
        (head if i % 2 == 0 else tail).append(item)
    return head + tail[::-1]


def select(
    items: Iterable[ContextItem],
    budget_tokens: int | None,
    *,
    order: Order = "edges",
    separator_tokens: int = 2,
) -> Selection:
    """Choose and order items to fit ``budget_tokens`` (``None``: keep all, still de-duplicated and ordered)."""
    pool = list(items)
    unique, dupes = dedupe(pool)
    position = {id(item): i for i, item in enumerate(unique)}
    by_relevance = sorted(unique, key=lambda it: (not it.pinned, -it.score, position[id(it)]))
    chosen: list[ContextItem] = []
    dropped: list[str] = []
    used = 0
    for item in by_relevance:
        cost = item.tokens + separator_tokens
        if budget_tokens is not None and used + cost > budget_tokens and not item.pinned:
            dropped.append(item.key)
            continue
        chosen.append(item)
        used += cost
    if order == "edges":
        chosen = edge_order(chosen)
    elif order == "original":
        chosen.sort(key=lambda it: position[id(it)])
    return Selection(items=chosen, budget=budget_tokens, tokens=used, dropped=dropped, duplicates=dupes)


def record_selection(name: str, selection: Selection) -> None:
    """Attach the selection to the current span (``context.<name>.*``) for tracing."""
    sp = trace.get_current_span()
    if not sp.is_recording():
        return
    sp.set_attribute(f"context.{name}.tokens", selection.tokens)
    sp.set_attribute(f"context.{name}.items", len(selection.items))
    sp.set_attribute(f"context.{name}.dropped", len(selection.dropped))
    sp.set_attribute(f"context.{name}.duplicates", len(selection.duplicates))
    if selection.budget is not None:
        sp.set_attribute(f"context.{name}.budget", selection.budget)
