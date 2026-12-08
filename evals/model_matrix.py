"""Quality × cost × latency for one task across models (spec §5.4).

    uv run python evals/model_matrix.py --task matching \\
        --models anthropic:claude-sonnet-5-5,anthropic:claude-haiku-5-5,ollama:qwen3.5:2b

Each model is set as an exact override for the task (no fallbacks, so a failure is attributed to the model
under test); the other tasks use --profile. Quality metric per task:

    offer_extraction → extraction F1      matching → status accuracy
    writing          → LLM-judge grounding review → share of drafts the reviewer passes

For offer_extraction and matching the run stops before the writer (cheaper). Cost and latency are those of the
task under test only.
"""

from __future__ import annotations

import argparse
import asyncio
import statistics
from typing import Any

from agentkit.llm.capabilities import errors, validate_models_config
from agentkit.llm.config import get_models_config
from agentkit.llm.registry import resolve_profile
from agentkit.tracing import setup_logging
from evals.common import CaseResult, Runner, load_golden, p95, save

METRIC = {
    "offer_extraction": ("extraction F1", lambda r: r.extraction.get("f1")),
    "matching": ("status accuracy", lambda r: r.status.get("accuracy")),
    "writing": ("grounding (judge)", lambda r: r.grounding),
    "review": ("drafts passed", lambda r: None),
}


def task_usage(r: CaseResult, task: str) -> tuple[float, float]:
    recs = [u for u in r.usage_records if u["task"] == task]
    return sum(u["cost_usd"] for u in recs), sum(u["latency_ms"] for u in recs) / 1000


async def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--task", required=True, choices=sorted(METRIC))
    parser.add_argument("--models", required=True, help="comma-separated provider:model list")
    parser.add_argument("--profile", default=None, help="profile for the other tasks")
    parser.add_argument("--only", action="append", default=None)
    parser.add_argument("--max-cost", type=float, default=5.0)
    args = parser.parse_args()
    setup_logging("WARNING", as_json=False)
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    cfg = get_models_config()
    for m in models:
        errs = errors(
            validate_models_config(cfg, profile=resolve_profile(args.profile), overrides={args.task: m})
        )
        if errs:
            raise SystemExit(f"{m}: " + "; ".join(e.message for e in errs))

    cases = load_golden(only=args.only)
    label, metric = METRIC[args.task]
    stop_early = args.task in ("offer_extraction", "matching")
    rows: list[dict[str, Any]] = []
    spent = 0.0
    async with Runner(stop_after_matching=stop_early) as runner:
        for model in models:
            quality: list[float] = []
            costs: list[float] = []
            lats: list[float] = []
            failures = 0
            for case in cases:
                if spent >= args.max_cost:
                    break
                r = await runner.run(
                    case,
                    profile=args.profile,
                    overrides={args.task: model},
                    judge=args.task == "writing",
                    max_cost=args.max_cost - spent,
                )
                spent += r.cost_usd
                cost, lat = task_usage(r, args.task)
                if args.task == "review":
                    value: float | None = 1.0 if r.review_rounds == 1 else 0.0
                else:
                    value = metric(r)
                if not r.ok or value is None:
                    failures += 1
                else:
                    quality.append(value)
                costs.append(cost)
                lats.append(lat)
                print(
                    f"{model:<36} {case.id:<45} {label} {value}  ${cost:.4f}  {lat:.1f}s {'' if r.ok else r.error}",
                    flush=True,
                )
            rows.append(
                {
                    "model": model,
                    "quality": statistics.fmean(quality) if quality else None,
                    "cost_per_run_usd": statistics.fmean(costs) if costs else None,
                    "latency_p50_s": statistics.median(lats) if lats else None,
                    "latency_p95_s": p95(lats),
                    "failures": failures,
                }
            )
    path = save(
        "matrix",
        {"task": args.task, "metric_label": label, "profile": args.profile, "cases": len(cases)},
        {"rows": rows},
    )
    for row in rows:
        print(row)
    print(f"saved {path.name} and evals/report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
