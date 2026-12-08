"""Create the next feature specification (``specs/NNN-<slug>/``) from ``specs/000-template``.

    uv run python scripts/new_spec.py "Quick check mode"            # -> specs/012-quick-check-mode/
    uv run python scripts/new_spec.py "Quick check mode" --section 9.4
Also creates the next ADR with ``--adr "Title"`` (``docs/adr/NNNN-<slug>.md``).
"""

from __future__ import annotations

import argparse
import re
import unicodedata
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPECS = ROOT / "specs"
ADRS = ROOT / "docs" / "adr"


def slugify(title: str) -> str:
    ascii_ = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_.lower()).strip("-")
    if not slug:
        raise SystemExit("title must contain letters or digits")
    return slug[:60]


def next_number(folder: Path, pattern: str) -> int:
    numbers = [int(m.group(1)) for p in folder.glob("*") if (m := re.match(pattern, p.name))]
    return max(numbers, default=0) + 1


def new_spec(title: str, section: str | None = None) -> Path:
    number = next_number(SPECS, r"^(\d{3})-")
    target = SPECS / f"{number:03d}-{slugify(title)}"
    if target.exists():
        raise SystemExit(f"{target} already exists")
    target.mkdir(parents=True)
    for name in ("requirements.md", "design.md", "tasks.md"):
        text = (SPECS / "000-template" / name).read_text(encoding="utf-8")
        text = text.replace("NNN", f"{number:03d}").replace("<feature name>", title)
        if section:
            text = text.replace("§<n>", f"§{section}")
        (target / name).write_text(text, encoding="utf-8")
    return target


def new_adr(title: str) -> Path:
    number = next_number(ADRS, r"^(\d{4})-")
    target = ADRS / f"{number:04d}-{slugify(title)}.md"
    text = (ADRS / "0000-template.md").read_text(encoding="utf-8")
    text = (
        text.replace("NNNN", f"{number:04d}")
        .replace("<short title of the decision>", title)
        .replace("YYYY-MM-DD", date.today().isoformat())
        .replace("proposed | accepted | superseded by NNNN", "proposed")
    )
    target.write_text(text, encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("title", nargs="?", help="feature title")
    parser.add_argument("--section", help="docs/spec.md section the feature implements")
    parser.add_argument("--adr", metavar="TITLE", help="create an ADR instead of a feature spec")
    args = parser.parse_args(argv)
    if args.adr:
        print(new_adr(args.adr).relative_to(ROOT))
    elif args.title:
        print(new_spec(args.title, args.section).relative_to(ROOT))
    else:
        parser.error("give a feature title or --adr TITLE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
