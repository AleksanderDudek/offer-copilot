"""Write the API's OpenAPI document to ``web/openapi.json`` (the UI's types are generated from it: ``pnpm gen:api``).

``--check`` fails when the file is out of date (CI). The app is built without starting it: no database needed.
"""

from __future__ import annotations

import argparse
import json
import sys

from app.config import ROOT, Settings
from app.main import create_app

TARGET = ROOT / "web" / "openapi.json"


def render() -> str:
    app = create_app(Settings(_env_file=None))  # defaults only: the document must not depend on a local .env
    return json.dumps(app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if web/openapi.json is out of date")
    args = parser.parse_args()
    doc = render()
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != doc:
            print(
                "web/openapi.json is out of date: run `uv run python scripts/export_openapi.py`, then `pnpm gen:api`"
            )
            return 1
        return 0
    TARGET.write_text(doc, encoding="utf-8")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
