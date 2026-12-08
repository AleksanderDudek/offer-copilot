"""Keep the Helm chart's copy of the configuration in step with ``config/`` (specs/014 AC6).

Helm reads files only from inside the chart, so ``deploy/helm/offer-copilot/files/config/`` holds a copy of every
``config/*.yaml``; the chart's ConfigMap carries them into the pods (``config.overrides`` in values replaces one
file for one deployment). The copy is generated: edit ``config/``, then run this.

    uv run python scripts/sync_chart_config.py          # copy config/*.yaml into the chart
    uv run python scripts/sync_chart_config.py --check  # exit 1 when the chart's copy differs (CI)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.config import ROOT

SOURCE = ROOT / "config"
TARGET = ROOT / "deploy" / "helm" / "offer-copilot" / "files" / "config"


def drift(source: Path = SOURCE, target: Path = TARGET) -> list[str]:
    """What differs between ``source/*.yaml`` and ``target/*.yaml``, one line per file; empty when in step."""
    want = {p.name: p.read_bytes() for p in sorted(source.glob("*.yaml"))}
    have = {p.name: p.read_bytes() for p in sorted(target.glob("*.yaml"))} if target.is_dir() else {}
    out = [f"missing in the chart: {n}" for n in sorted(set(want) - set(have))]
    out += [f"not in config/: {n}" for n in sorted(set(have) - set(want))]
    out += [f"differs: {n}" for n in sorted(set(want) & set(have)) if want[n] != have[n]]
    return out


def sync(source: Path = SOURCE, target: Path = TARGET) -> None:
    target.mkdir(parents=True, exist_ok=True)
    wanted = {p.name for p in source.glob("*.yaml")}
    for stale in target.glob("*.yaml"):
        if stale.name not in wanted:
            stale.unlink()
    for p in source.glob("*.yaml"):
        (target / p.name).write_bytes(p.read_bytes())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="exit 1 when the chart's copy differs")
    ap.add_argument("--source", type=Path, default=SOURCE, help=argparse.SUPPRESS)
    ap.add_argument("--target", type=Path, default=TARGET, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.check:
        problems = drift(args.source, args.target)
        if problems:
            print(
                "the chart's configuration is out of date (run `uv run python scripts/sync_chart_config.py`):\n  "
                + "\n  ".join(problems),
                file=sys.stderr,
            )
            return 1
        print("the chart's configuration matches config/")
        return 0
    sync(args.source, args.target)
    print(
        f"copied config/*.yaml to {args.target.relative_to(ROOT) if args.target.is_relative_to(ROOT) else args.target}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
