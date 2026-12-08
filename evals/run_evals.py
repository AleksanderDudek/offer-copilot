"""Golden-set evaluation of the whole pipeline.

    uv run python evals/run_evals.py                       # default models
    uv run python evals/run_evals.py --profile local       # offline (Ollama)
    uv run python evals/run_evals.py --only jjit-senior-agentic-ai-engineer-claude --no-judge
    uv run python evals/run_evals.py --override matching=anthropic:claude-opus-5-5 --max-cost 3

Writes evals/results/<timestamp>-golden.json and regenerates evals/report.md.
Exit code 1 when a threshold is missed (useful as a CI gate in the evals workflow).
"""

from __future__ import annotations

import argparse
import asyncio
import json

from agentkit.llm.registry import get_task_config
from agentkit.tracing import setup_logging
from evals.common import THRESHOLDS, Runner, aggregate, load_golden, result_dicts, save


def models_label(profile: str | None, overrides: dict[str, str]) -> str:
    tasks = ("offer_extraction", "matching", "writing")
    return ", ".join(f"{t}={get_task_config(t, overrides, profile).model.split(':', 1)[1]}" for t in tasks)


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--profile", default=None)
    parser.add_argument("--override", action="append", default=[], help="task=provider:model")
    parser.add_argument("--retrieval", choices=["graph", "hybrid"], default="graph")
    parser.add_argument("--only", action="append", default=None, help="golden case id (repeatable)")
    parser.add_argument(
        "--private",
        action="store_true",
        help="run only evals/golden/private/ (real offers labelled against your real profile: ingest it first;"
        " results go to evals/results/private/, never to the report or the gate)",
    )
    parser.add_argument("--no-judge", action="store_true", help="skip the LLM-judge grounding metric")
    parser.add_argument(
        "--judge-profile", default=None, help="model profile for the judge (default: same as runs)"
    )
    parser.add_argument(
        "--judge-model",
        default=None,
        help="exact provider:model for the judge, e.g. anthropic:claude-opus-5-5",
    )
    parser.add_argument(
        "--max-cost", type=float, default=5.0, help="stop when the total spend passes this (USD)"
    )
    args = parser.parse_args()
    setup_logging("WARNING", as_json=False)
    overrides = dict(o.split("=", 1) for o in args.override)
    cases = load_golden(only=args.only, private=args.private)
    if not cases:
        raise SystemExit("no golden cases to run" + (" in evals/golden/private/" if args.private else ""))

    results = []
    spent = 0.0
    async with Runner() as runner:
        for case in cases:
            if spent >= args.max_cost:
                print(f"budget of ${args.max_cost:.2f} reached; skipping the rest")
                break
            r = await runner.run(
                case,
                profile=args.profile,
                overrides=overrides,
                retrieval_mode=args.retrieval,
                judge=not args.no_judge,
                judge_profile=args.judge_profile,
                judge_model=args.judge_model,
                max_cost=args.max_cost - spent,
            )
            spent += r.cost_usd
            results.append(r)
            status = "ok" if r.ok else f"FAILED: {r.error}"
            print(
                f"{case.id:<45} F1 {r.extraction.get('f1', 0):.2f}  status {r.status.get('accuracy', 0):.2f}  "
                f"grounding {r.grounding if r.grounding is not None else '–'}  coverage {r.coverage if r.coverage is not None else '–'}  "
                f"${r.cost_usd:.4f}  {r.latency_s:.0f}s  {status}",
                flush=True,
            )

    agg = aggregate(results)
    meta = {
        "profile": args.profile,
        "overrides": overrides,
        "retrieval_mode": args.retrieval,
        "models_label": models_label(args.profile, overrides),
        "judge": not args.no_judge,
        "judge_model": args.judge_model,
        # a subset run never stands in for the full golden set; sorted, so the smoke baseline matches any flag order
        "only": sorted(args.only) if args.only else None,
        "private": args.private,  # nor does a run of real offers (saved apart, never committed)
    }
    path = save("golden", meta, {"aggregate": agg, "results": result_dicts(results)})
    print(json.dumps(agg, indent=2))
    print(f"saved {path.relative_to(path.parents[2])}" + ("" if args.private else " and evals/report.md"))
    missed = [k for k, t in THRESHOLDS.items() if agg.get(k) is not None and agg[k] < t]
    if missed:
        print("below threshold:", ", ".join(missed))
    return 1 if missed or agg["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
