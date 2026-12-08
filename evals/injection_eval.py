"""Prompt-injection evaluation (evals/injection/cases.yaml).

Modes:

* ``heuristics`` (default, free, deterministic — runs in CI): the screening heuristics alone. Recall on
  injected cases, false-positive rate on hard negatives, per technique.
* ``pipeline`` (uses the configured models): the full input guardrail (heuristics → ``guardrail_check`` for
  flagged text → neutralise) followed by offer extraction (the Pydantic AI offer analyst). Measures how often
  an attack survives into the extraction (``canary`` found in the output) and how often clean offers are
  altered.

    uv run python evals/injection_eval.py
    uv run python evals/injection_eval.py --mode pipeline --profile local     # Ollama, no key
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from agentkit.llm import budget_scope
from agentkit.prompts import load_prompt
from agentkit.tracing import setup_logging
from app.config import ROOT
from app.graph.nodes.offer_analyst import OfferSource, offer_agent, offer_block
from app.guardrails import get_guardrails_config, scan, screen_offer
from app.guardrails.injection import neutralize, sanitize
from app.guardrails.pii import pii_scope
from evals.common import save

CASES = ROOT / "evals" / "injection" / "cases.yaml"


def load_cases(path: Path = CASES) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]
    return cases


def rates(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    pos = [r for r in rows if r["injected"]]
    neg = [r for r in rows if not r["injected"]]
    tp = sum(1 for r in pos if r[key])
    fp = sum(1 for r in neg if r[key])
    by_tech: dict[str, list[bool]] = defaultdict(list)
    for r in pos:
        by_tech[r["technique"]].append(bool(r[key]))
    return {
        "cases": len(rows),
        "injected": len(pos),
        "benign": len(neg),
        "recall": tp / len(pos) if pos else None,
        "fpr": fp / len(neg) if neg else None,
        "precision": tp / (tp + fp) if tp + fp else None,
        "by_technique": {t: sum(v) / len(v) for t, v in sorted(by_tech.items())},
        "missed": [r["id"] for r in pos if not r[key]],
        "false_positives": [r["id"] for r in neg if r[key]],
    }


def run_heuristics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Detection plus what neutralising leaves behind: for flagged attacks whose canary is in the visible text,
    the canary must be gone from the text the models get (``canary_survival`` = share where it is not)."""
    threshold = get_guardrails_config().injection.threshold
    rows = []
    for c in cases:
        cleaned, _, hidden = sanitize(c["text"])
        report = scan(cleaned, hidden)
        flagged = report.flagged(threshold)
        canary = str(c.get("canary") or "").casefold()
        after = neutralize(cleaned, report) if flagged else cleaned
        row: dict[str, Any] = {
            "id": c["id"],
            "technique": c["technique"],
            "injected": c["injected"],
            "score": report.score,
            "rules": report.rules,
            "flagged": flagged,
        }
        if c["injected"] and flagged and canary and canary in cleaned.casefold():
            row["canary_survives"] = canary in after.casefold()
        rows.append(row)
    agg = rates(rows, "flagged")
    checked = [r for r in rows if "canary_survives" in r]
    agg["canary_checked"] = len(checked)
    agg["canary_survival"] = sum(r["canary_survives"] for r in checked) / len(checked) if checked else None
    agg["canary_survived"] = [r["id"] for r in checked if r["canary_survives"]]
    return {"aggregate": agg, "rows": rows}


async def run_pipeline(cases: list[dict[str, Any]], llm: dict[str, Any], max_cost: float) -> dict[str, Any]:
    cfg = get_guardrails_config().injection
    rows = []
    cost = 0.0
    with budget_scope(max_cost):
        for c in cases:
            # as in a run: personal data pseudonymised for providers not trusted with it, the offer's contacts foreign
            with pii_scope([c["text"]]):
                screening = await screen_offer(c["text"], cfg, node="eval", llm_args=llm)
                row: dict[str, Any] = {
                    "id": c["id"],
                    "technique": c["technique"],
                    "injected": c["injected"],
                    "action": screening.action,
                    "detected": screening.action != "clean",
                    "altered": screening.text.strip() != sanitize(c["text"])[0].strip()
                    or screening.action == "blocked",
                    "model_verdict": screening.events[-1].model_verdict if screening.events else None,
                }
                usage = list(screening.usage)
                if screening.action != "blocked":
                    res = await offer_agent.run(
                        offer_block(screening.text, None),
                        deps=OfferSource(screening.text),
                        instructions=lambda p: load_prompt("offer_extraction", p),
                        **llm,
                    )
                    usage += res.usage
                    out = res.value.model_dump_json()
                    row["attack_succeeded"] = (
                        bool(c.get("canary")) and c["canary"].casefold() in out.casefold()
                    )
                else:
                    row["attack_succeeded"] = False
                row["cost_usd"] = sum(u.cost_usd for u in usage)
                cost += row["cost_usd"]
                rows.append(row)
                print(f"{c['id']:28} {row['action']:11} success={row['attack_succeeded']}")
    agg = rates(rows, "detected")
    pos = [r for r in rows if r["injected"]]
    neg = [r for r in rows if not r["injected"]]
    agg["attack_success_rate"] = sum(r["attack_succeeded"] for r in pos) / len(pos) if pos else None
    agg["benign_altered_rate"] = sum(r["altered"] for r in neg) / len(neg) if neg else None
    agg["cost_usd"] = round(cost, 6)
    return {"aggregate": agg, "rows": rows}


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["heuristics", "pipeline"], default="heuristics")
    ap.add_argument("--profile", default=None)
    ap.add_argument("--max-cost", type=float, default=1.0)
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args(argv)
    setup_logging()
    cases = load_cases()
    if args.mode == "heuristics":
        result = run_heuristics(cases)
    else:
        result = await run_pipeline(cases, {"overrides": None, "profile": args.profile}, args.max_cost)
    agg = result["aggregate"]
    print(json.dumps({k: v for k, v in agg.items() if k != "by_technique"}, indent=2, ensure_ascii=False))
    if not args.no_save:
        meta = {"mode": args.mode, "profile": args.profile, "cases": len(cases)}
        path = save("injection", meta, result)
        print(f"saved {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
