"""Generate the agent rule files from ``docs/constitution.md`` (one source of truth).

uv run python scripts/gen_agent_rules.py           # write CLAUDE.md, AGENTS.md, .github/copilot-instructions.md
uv run python scripts/gen_agent_rules.py --check   # CI: exit 1 if any file is out of date
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONSTITUTION = ROOT / "docs" / "constitution.md"
START, END = "<!-- rules:start -->", "<!-- rules:end -->"
NOTICE = (
    "> Wygenerowane z `docs/constitution.md` przez `scripts/gen_agent_rules.py` — nie edytuj ręcznie; "
    "zmień konstytucję i uruchom generator."
)

CLAUDE_EXTRA = """## Claude Code w tym repo
- Skille (`.claude/skills/`): `new-spec`, `add-mcp-tool`, `add-llm-task`, `run-evals`, `write-adr`.
- Subagenci (`.claude/agents/`): `spec-reviewer`, `test-writer`, `reviewer`, `security-reviewer`, `eval-analyst`.
- Komendy (`.claude/commands/`): `/implement-task <spec> <n>`, `/review-pr`, `/eval-diff`.
- Hooki (`.claude/settings.json`): po edycji `.py` — `ruff format` + szybkie testy powiązanego modułu;
  przed `git commit` — skan sekretów; po zmianie promptów/modeli — przypomnienie o eval-gate.
- Serwery MCP projektu (`.mcp.json`): `offer-profile-kb`, `offer-tracker` — możesz z nich korzystać przy pracy.
"""

AGENTS_EXTRA = """## Dla agentów (Codex, Cursor, Gemini, inne)
- Te same zasady obowiązują każdego agenta; szablony specyfikacji: `specs/000-template/`, ADR: `docs/adr/0000-template.md`.
- Gotowe procedury (pisane dla Claude Code, czytelne dla każdego): `.claude/skills/*/SKILL.md`.
"""

COPILOT_EXTRA = """## GitHub Copilot
- Proponując kod, trzymaj się powyższych zasad architektury; w razie wątpliwości wskaż odpowiednią specyfikację w `specs/`.
"""


def rules() -> str:
    text = CONSTITUTION.read_text(encoding="utf-8")
    try:
        body = text.split(START, 1)[1].split(END, 1)[0]
    except IndexError as exc:
        raise SystemExit(f"{CONSTITUTION}: missing {START} / {END} markers") from exc
    return body.strip()


def outputs() -> dict[Path, str]:
    body = rules()
    return {
        ROOT / "CLAUDE.md": f"# Offer Copilot — zasady pracy\n\n{NOTICE}\n\n{body}\n\n{CLAUDE_EXTRA}",
        ROOT
        / "AGENTS.md": f"# Offer Copilot — zasady dla agentów AI\n\n{NOTICE}\n\n{body}\n\n{AGENTS_EXTRA}",
        ROOT / ".github" / "copilot-instructions.md": (
            f"# Offer Copilot — instrukcje dla GitHub Copilot\n\n{NOTICE}\n\n{body}\n\n{COPILOT_EXTRA}"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if a generated file is out of date")
    args = parser.parse_args(argv)
    stale = []
    for path, content in outputs().items():
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == content:
            continue
        if args.check:
            stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print(
            "out of date (run `uv run python scripts/gen_agent_rules.py`): " + ", ".join(stale),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
