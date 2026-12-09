"""Eval gate: the newest results must not fall below the baselines in ``evals/baseline/*.json``.

A baseline names a result kind, which results it applies to (``where``: dotted paths into the result →
expected values) and checks (``metric``: dotted path, ``min`` / ``max``). List items are selected with
``[key=value]``, e.g. ``rows[strategy=markdown_headers].mrr@5``.

    uv run python evals/gate.py                                  # newest matching result per baseline
    uv run python evals/gate.py --since 20261208T120000Z --require injection,chunking
    uv run python evals/gate.py --update                         # move bounds to the newest results (review the diff!)

Exit code 1 when a check fails or a required result is missing. The table also goes to ``$GITHUB_STEP_SUMMARY``.
Results are read from ``EVAL_RESULTS_DIR`` when set (CI: a fresh directory, so files committed in a PR cannot
stand in for this run's results), otherwise from ``evals/results``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RESULTS = Path(os.environ.get("EVAL_RESULTS_DIR") or ROOT / "evals" / "results")
BASELINES = ROOT / "evals" / "baseline"

_SEL = re.compile(r"^(?P<name>[^\[]+)\[(?P<key>[^=\]]+)=(?P<value>[^\]]+)\]$")


def resolve(data: Any, path: str) -> Any:
    """Dotted path with ``name[key=value]`` list selection; ``None`` when any step is missing."""
    cur = data
    for seg in path.split("."):
        m = _SEL.match(seg)
        name = m.group("name") if m else seg
        if not isinstance(cur, dict) or name not in cur:
            return None
        cur = cur[name]
        if m:
            if not isinstance(cur, list):
                return None
            cur = next((x for x in cur if str(x.get(m.group("key"))) == m.group("value")), None)
    return cur


def load_results(since: str | None) -> list[dict[str, Any]]:
    runs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(RESULTS.glob("*.json"), reverse=True)]
    return [r for r in runs if since is None or str(r.get("created_at", "")) >= since]


def matches(result: dict[str, Any], baseline: dict[str, Any]) -> bool:
    """Whether the gate compares ``result`` with ``baseline``: the same kind, every ``where`` value, and not a run on
    private (real) offers, which is not comparable and never a baseline. The SDLC report uses it too (specs/016)."""
    if result.get("kind") != baseline["kind"] or resolve(result, "meta.private"):
        return False
    return all(resolve(result, k) == v for k, v in baseline.get("where", {}).items())


def newest(results: list[dict[str, Any]], baseline: dict[str, Any]) -> dict[str, Any] | None:
    """The first matching result of ``results`` (``load_results`` sorts newest first)."""
    return next((r for r in results if matches(r, baseline)), None)


def check(baseline: dict[str, Any], result: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows = []
    for c in baseline["checks"]:
        value = resolve(result, c["metric"]) if result else None
        ok = (
            value is not None
            and ("min" not in c or value >= c["min"])
            and ("max" not in c or value <= c["max"])
        )
        bound = f"≥ {c['min']}" if "min" in c else f"≤ {c['max']}"
        rows.append({"metric": c["metric"], "bound": bound, "value": value, "ok": ok})
    return rows


def update(baseline: dict[str, Any], result: dict[str, Any], path: Path) -> None:
    tol = float(baseline.get("tolerance", 0.0))
    for c in baseline["checks"]:
        value = resolve(result, c["metric"])
        if isinstance(value, (int, float)):
            if "min" in c:
                c["min"] = round(max(0.0, value - tol), 4)
            if "max" in c:
                c["max"] = round(value + tol, 4)
    path.write_text(json.dumps(baseline, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def fmt(v: Any) -> str:
    return "missing" if v is None else (f"{v:.3f}" if isinstance(v, float) else str(v))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--since", help="only results created at or after this UTC stamp (YYYYmmddTHHMMSSZ)")
    ap.add_argument("--require", default="", help="comma-separated baselines that must have a result")
    ap.add_argument("--update", action="store_true", help="rewrite bounds from the newest results")
    args = ap.parse_args(argv)
    required = {x for x in args.require.split(",") if x}
    results = load_results(args.since)
    lines = ["## Eval gate", "", "| Baseline | Check | Bound | Now | |", "|---|---|---|---|---|"]
    failed = False
    for path in sorted(BASELINES.glob("*.json")):
        baseline = json.loads(path.read_text(encoding="utf-8"))
        name = path.stem
        result = newest(results, baseline)
        if result is None:
            status = "❌ missing" if name in required else "skipped (no result)"
            failed |= name in required
            lines.append(f"| {name} | – | – | – | {status} |")
            continue
        if args.update:
            update(baseline, result, path)
            lines.append(f"| {name} | updated from {result['created_at']} | | | |")
            continue
        for row in check(baseline, result):
            failed |= not row["ok"]
            lines.append(
                f"| {name} ({result['created_at']}) | `{row['metric']}` | {row['bound']} | {fmt(row['value'])} "
                f"| {'✅' if row['ok'] else '❌'} |"
            )
    table = "\n".join(lines) + "\n"
    print(table)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(table)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
