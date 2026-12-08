"""Evidence bookkeeping: chunk ids <-> short labels (E1, E2 ...) shown to models.

Models copy short labels far more reliably than UUIDs; every label a model returns is validated and mapped
back to a real chunk id, unknown labels are dropped. Rendering with a token budget goes through
``agentkit.context.select`` (cited evidence pinned, duplicates dropped, best items at the edges).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from typing import Any

from agentkit.context import ContextItem, Selection, record_selection, select
from app.models.schemas import Evidence, GraphPath

_LABEL = re.compile(r"^E(\d+)$", re.IGNORECASE)


class EvidenceRegistry:
    def __init__(self, items: Iterable[Evidence] = ()) -> None:
        self._by_chunk: dict[str, Evidence] = {}
        self._labels: dict[str, str] = {}  # label -> chunk_id
        self._label_of: dict[str, str] = {}  # chunk_id -> label
        for e in items:
            self.add_evidence(e)

    def add_evidence(self, e: Evidence) -> str:
        if e.chunk_id in self._by_chunk:
            existing = self._by_chunk[e.chunk_id]
            for p in e.paths:
                if p not in existing.paths:
                    existing.paths.append(p)
            return self._label_of[e.chunk_id]
        label = f"E{len(self._labels) + 1}"
        self._by_chunk[e.chunk_id] = e
        self._labels[label] = e.chunk_id
        self._label_of[e.chunk_id] = label
        return label

    def add_hit(
        self,
        hit: dict[str, Any],
        requirement: str | None = None,
        match_type: str | None = None,
        paths: Iterable[dict[str, Any]] = (),
    ) -> str:
        return self.add_evidence(
            Evidence(
                chunk_id=hit["chunk_id"],
                doc_id=hit.get("doc_id"),
                doc_title=hit.get("doc_title"),
                heading=hit.get("heading"),
                text=hit["text"],
                score=float(hit.get("score") or 0.0),
                requirement=requirement,
                match_type=match_type,
                paths=[
                    GraphPath(
                        nodes=p["nodes"],
                        relations=p["relations"],
                        evidence_chunk_ids=p.get("evidence_chunk_ids", []),
                    )
                    for p in paths
                    if hit["chunk_id"] in p.get("evidence_chunk_ids", [])
                ],
            )
        )

    def label(self, chunk_id: str) -> str | None:
        return self._label_of.get(chunk_id)

    def resolve(self, refs: Iterable[str], only: Collection[str] | None = None) -> list[str]:
        """Labels (or raw chunk ids) from a model -> known chunk ids, de-duplicated, order kept. With ``only``, just
        the evidence the model was shown counts (a batch cannot cite another batch's evidence)."""
        out: list[str] = []
        for ref in refs:
            ref = ref.strip().strip("[]")
            chunk_id = (
                self._labels.get(ref.upper())
                if _LABEL.match(ref)
                else (ref if ref in self._by_chunk else None)
            )
            if chunk_id and chunk_id not in out and (only is None or chunk_id in only):
                out.append(chunk_id)
        return out

    def items(self) -> list[Evidence]:
        return list(self._by_chunk.values())

    def __len__(self) -> int:
        return len(self._by_chunk)

    def selection(
        self,
        *,
        max_chars: int = 900,
        limit: int = 40,
        only: Iterable[str] | None = None,
        budget_tokens: int | None = None,
        prefer: Iterable[str] = (),
    ) -> Selection:
        """Evidence blocks to show, duplicates dropped. Without a budget: registry order, first ``limit``. With a
        budget: ``prefer`` (e.g. chunks the match report cites) pinned, then by retrieval score, de-duplicated,
        trimmed to the budget and edge-ordered."""
        wanted = set(only) if only is not None else None
        pinned = set(prefer)
        items: list[ContextItem] = []
        for label, chunk_id in self._labels.items():
            if wanted is not None and chunk_id not in wanted:
                continue
            e = self._by_chunk[chunk_id]
            text = e.text if len(e.text) <= max_chars else e.text[: max_chars - 1] + "…"
            where = " › ".join(x for x in (e.doc_title, e.heading) if x)
            items.append(
                ContextItem(
                    key=label,
                    text=text,
                    header=f"[{label}] {where}",
                    score=e.score,
                    pinned=chunk_id in pinned,
                )
            )
        if budget_tokens is None and not pinned:
            return select(items[:limit], None, order="original")
        items.sort(key=lambda it: (not it.pinned, -it.score))
        return select(items[:limit], budget_tokens, order="edges")

    def render(
        self,
        max_chars: int = 900,
        limit: int = 40,
        only: Iterable[str] | None = None,
        budget_tokens: int | None = None,
        prefer: Iterable[str] = (),
    ) -> str:
        sel = self.selection(
            max_chars=max_chars, limit=limit, only=only, budget_tokens=budget_tokens, prefer=prefer
        )
        record_selection("evidence", sel)
        return "\n\n".join(i.rendered for i in sel.items)
