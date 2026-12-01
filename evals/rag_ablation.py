"""RAG vs GraphRAG ablation on the golden set.

Two modes:

* ``--mode retrieval`` (default, no LLM, free): feeds the golden requirements straight to retrieval and
  scores the status retrieval alone implies. GraphRAG uses ``graph_search``'s match_type; plain RAG uses the
  only signal it has - whether a top hit names the skill. Isolates what the graph contributes.
* ``--mode pipeline``: the full pipeline twice per case, ``profile_matcher`` restricted to ``search`` vs
  ``search + graph_search``; reports status accuracy (incl. transferable) and grounding.

    uv run python evals/rag_ablation.py
    uv run python evals/rag_ablation.py --mode pipeline --profile local
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from typing import Any

from app.observability import setup_logging
from evals.common import Runner, aggregate, load_golden, result_dicts, save, taxonomy
from evals.run_evals import models_label


async def retrieval_only(cases: list[Any]) -> dict[str, Any]:
    tax = taxonomy()
    arms: dict[str, list[dict[str, Any]]] = {"hybrid RAG": [], "GraphRAG": []}
    async with Runner() as runner:
        assert runner.tools is not None
        for case in cases:
            for skill, expected in case.statuses.items():
                g = await runner.tools.call("profile_kb", "graph_search", {"skill": skill, "hops": 2, "k": 4})
                graph_status = {"direct": "direct", "transferable": "transferable"}.get(
                    g["match_type"], "missing"
                )
                s = await runner.tools.call("profile_kb", "search", {"query": skill, "k": 4})
                names = {skill, tax.resolve_name(skill) or skill}
                named = any(
                    re.search(rf"(?<!\w){re.escape(n)}(?!\w)", f"{h['heading']} {h['text']}", re.IGNORECASE)
                    for h in s["hits"]
                    for n in names
                )
                arms["GraphRAG"].append(
                    {"case": case.id, "skill": skill, "expected": expected, "got": graph_status}
                )
                arms["hybrid RAG"].append(
                    {
                        "case": case.id,
                        "skill": skill,
                        "expected": expected,
                        "got": "direct" if named else "missing",
                    }
                )

    def acc(rows: list[dict[str, Any]], kind: str | None = None) -> float | None:
        sel = [r for r in rows if kind is None or r["expected"] == kind]
        return sum(r["expected"] == r["got"] for r in sel) / len(sel) if sel else None

    summary = {
        name: {
            "status_accuracy": acc(rows),
            "transferable_accuracy": acc(rows, "transferable"),
            "missing_accuracy": acc(rows, "missing"),
            "direct_accuracy": acc(rows, "direct"),
            "grounding": None,
            "cost_per_run_usd": 0.0,
        }
        for name, rows in arms.items()
    }
    errors = [r for r in arms["GraphRAG"] if r["expected"] != r["got"]]
    return {"arms": summary, "rows": arms, "graph_errors": errors}


async def pipeline(cases: list[Any], profile: str | None, max_cost: float) -> dict[str, Any]:
    out: dict[str, Any] = {"arms": {}, "results": {}}
    spent = 0.0
    async with Runner() as runner:
        for name, mode in (("hybrid RAG", "hybrid"), ("GraphRAG", "graph")):
            results = []
            for case in cases:
                if spent >= max_cost:
                    break
                r = await runner.run(case, profile=profile, retrieval_mode=mode, max_cost=max_cost - spent)
                spent += r.cost_usd
                results.append(r)
                print(
                    f"{name:<11} {case.id:<45} status {r.status.get('accuracy', 0):.2f}  grounding {r.grounding}  ${r.cost_usd:.4f}",
                    flush=True,
                )
            agg = aggregate(results)
            rows = [row for r in results if r.ok for row in r.status.get("rows", [])]
            missing = [x for x in rows if x["expected"] == "missing"]
            agg["missing_accuracy"] = sum(x["ok"] for x in missing) / len(missing) if missing else None
            out["arms"][name] = agg
            out["results"][name] = result_dicts(results)
    return out


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--mode", choices=["retrieval", "pipeline"], default="retrieval")
    parser.add_argument("--profile", default=None)
    parser.add_argument("--only", action="append", default=None)
    parser.add_argument("--max-cost", type=float, default=5.0)
    args = parser.parse_args()
    setup_logging("WARNING", as_json=False)
    cases = load_golden(only=args.only)
    if args.mode == "retrieval":
        payload = await retrieval_only(cases)
        label = "no LLM"
    else:
        payload = await pipeline(cases, args.profile, args.max_cost)
        label = models_label(args.profile, {})
    a, g = payload["arms"]["hybrid RAG"], payload["arms"]["GraphRAG"]
    notes = []
    if a.get("status_accuracy") is not None and g.get("status_accuracy") is not None:
        notes.append(
            f"GraphRAG − RAG status accuracy: {100 * (g['status_accuracy'] - a['status_accuracy']):+.0f} pp"
        )
    if a.get("transferable_accuracy") is not None and g.get("transferable_accuracy") is not None:
        notes.append(
            f"GraphRAG − RAG on transferable skills: {100 * (g['transferable_accuracy'] - a['transferable_accuracy']):+.0f} pp"
        )
    for e in payload.get("graph_errors", [])[:12]:
        notes.append(f"GraphRAG miss: {e['case']} / {e['skill']}: expected {e['expected']}, got {e['got']}")
    path = save(
        "ablation",
        {"mode": args.mode, "profile": args.profile, "models_label": label, "cases": len(cases)},
        {**payload, "notes": notes},
    )
    print(json.dumps(payload["arms"], indent=2))
    print("\n".join(notes))
    print(f"saved {path.name} and evals/report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
