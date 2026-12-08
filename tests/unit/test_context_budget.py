"""agentkit.context budget: estimates, de-duplication, selection within a budget, edge ordering."""

from __future__ import annotations

from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agentkit.context import (
    ContextItem,
    dedupe,
    edge_order,
    estimate_tokens,
    fit_text,
    record_selection,
    remaining,
    select,
)
from agentkit.tracing import configure_tracing, shutdown_tracing, span
from app.graph.evidence import EvidenceRegistry
from app.models.schemas import Evidence


def item(key: str, text: str, score: float = 0.0, pinned: bool = False) -> ContextItem:
    return ContextItem(key=key, text=text, score=score, pinned=pinned)


def test_estimates_and_fit() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("x" * 35) == 10
    text = "\n".join(f"line {i} " + "y" * 40 for i in range(50))
    cut = fit_text(text, 100)
    assert len(cut) < len(text) and cut.endswith("[…truncated to fit the context budget]")
    assert fit_text("short", 100) == "short"
    assert remaining(None, "abc") is None
    assert remaining(10_000, "x" * 3500, reserve=1000) == 8000
    assert remaining(1000, "x" * 35_000) == 1500  # floor: evidence is never starved


def test_dedupe_drops_exact_and_contained_keeps_best() -> None:
    items = [
        item("a", "Python at Fintera", score=0.2),
        item("b", "python   at fintera", score=0.5),  # same text, better score
        item("c", "Built RAG in Python at Fintera with LangChain", score=0.1),
        item("d", "Kubernetes", score=0.9),
    ]
    kept, dupes = dedupe(items)
    # "a"/"b" are inside "c" (longer) only when c is kept first; c has the lowest score, so b wins over a,
    # then c (not contained in b) is kept too; a is dropped as a duplicate of b.
    assert [i.key for i in kept] == ["b", "c", "d"]
    assert dupes == ["a"]
    pinned_kept, _ = dedupe([item("x", "same"), item("y", "same", pinned=True)])
    assert [i.key for i in pinned_kept] == ["y"]


def test_edge_order_puts_best_at_both_ends() -> None:
    ranked = [item(k, k) for k in "12345"]
    assert [i.key for i in edge_order(ranked)] == ["1", "3", "5", "4", "2"]


def test_select_fills_budget_pinned_first() -> None:
    items = [
        item("low", "l" * 350, score=0.1),
        item("high", "h" * 350, score=0.9),
        item("mid", "m" * 350, score=0.5),
        item("cited", "c" * 350, score=0.0, pinned=True),
    ]
    sel = select(items, budget_tokens=210, order="relevance")  # each item ~102 tokens
    assert sel.keys == ["cited", "high"]
    assert sel.dropped == ["mid", "low"]
    assert sel.tokens <= 210
    # pinned items stay even when they alone exceed the budget
    assert select([item("p", "p" * 3500, pinned=True)], budget_tokens=10).keys == ["p"]
    # no budget: everything, original order
    assert select(items, None, order="original").keys == ["low", "high", "mid", "cited"]


def test_evidence_registry_budget_and_trace() -> None:
    reg = EvidenceRegistry()
    for i in range(6):
        reg.add_evidence(Evidence(chunk_id=f"c{i}", text=f"chunk {i} " + "z" * 700, score=i / 10))
    reg.add_evidence(Evidence(chunk_id="dup", text="chunk 5 " + "z" * 700, score=0.0))
    plain = reg.render()  # no budget: registry order, duplicates still dropped
    assert plain.count("[E") == 6 and plain.index("[E1]") < plain.index("[E6]")
    exporter = InMemorySpanExporter()
    configure_tracing(exporter=exporter)
    try:
        with span("node:test"):
            text = reg.render(budget_tokens=450, prefer=["c0"])
    finally:
        shutdown_tracing()
    labels = [line.split("]")[0] + "]" for line in text.split("\n") if line.startswith("[E")]
    assert labels[0] == "[E1]"  # pinned (cited) evidence first despite the lowest score
    assert "[E6]" in labels and "[E7]" not in labels  # best retrieval score kept, duplicate dropped
    assert len(labels) == 2
    [sp] = exporter.get_finished_spans()
    attrs = dict(sp.attributes or {})
    assert attrs["context.evidence.budget"] == 450
    assert attrs["context.evidence.duplicates"] == 1 and attrs["context.evidence.dropped"] == 4


def test_record_selection_without_tracing_is_a_noop() -> None:
    record_selection("x", select([item("a", "a")], None))
