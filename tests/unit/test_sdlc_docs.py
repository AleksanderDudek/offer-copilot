"""The way-of-working, presales and blueprint documents (specs/016 AC8–AC11): each has its sections, every
reference in it resolves, and no command, route or shell block escapes the check — so a document that tells a
reader to run something fails a unit test when that thing is renamed or removed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.config import ROOT
from scripts import gen_agent_rules
from tests.unit.doc_refs import malformed, refs, resolve, unresolved

PROCESS = {
    "docs/agentic-sdlc.md": ["The loop", "Roles", "Conventions", "Measuring"],
    "docs/ai-engineering-standards.md": [
        "Accepting agent output",
        "Paths that always need a human",
        "Prompts and LLM tasks",
        "Review findings",
        "Hardening checklists",
    ],
}
# what docs/spec.md §13.5 names: the model layer, guardrails, auth, MCP write tools, prompts, migrations, deploy, CI
CRITICAL = {
    "agentkit/llm",
    "app/guardrails",
    "app/api/auth.py",
    "mcp_servers/tracker",
    "prompts",
    "db/migrations",
    "deploy",
    ".github/workflows",
}
# an inline span that a reader would run or call: it must be a checked reference instead
COMMAND_SPAN = re.compile(
    r"^(uv|make|docker|pnpm|cd|git|gh|curl|python|npm)\s|^(GET|POST|PUT|PATCH|DELETE)\s+/"
)
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)
SPAN = re.compile(r"`([^`\n]+)`")


def documents() -> list[str]:
    """Every document of this spec that exists so far (the presales and blueprint ones arrive with T6 and T7)."""
    extra = sorted(
        p.relative_to(ROOT).as_posix()
        for folder in ("docs/presales", "docs/blueprints")
        for p in (ROOT / folder).glob("*.md")
    )
    return [*PROCESS, *extra]


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def headings(doc: str) -> list[str]:
    return re.findall(r"^## (.+)$", doc, re.M)


def section(doc: str, title: str) -> str:
    start = doc.index(f"## {title}\n")
    end = doc.find("\n## ", start + 1)
    return doc[start : end if end >= 0 else None]


def escapes(doc: str) -> list[str]:
    """Commands and routes written outside a checked reference, and shell-block lines that do not resolve."""
    found = []
    for language, block in FENCE.findall(doc):
        if language in ("bash", "sh", "shell", "console"):
            for line in block.splitlines():
                command = line.split("#", 1)[0].strip()
                if command and (why := resolve("cmd", command)) is not None:
                    found.append(f"{command} — {why}")
    prose = FENCE.sub("", doc)
    found += [
        f"`{s}` is not a cmd: or route: reference" for s in SPAN.findall(prose) if COMMAND_SPAN.match(s)
    ]
    return found


@pytest.mark.parametrize("path", list(PROCESS))
def test_process_docs_have_their_sections(path: str) -> None:
    assert headings(text(path)) == PROCESS[path]


@pytest.mark.parametrize("path", list(PROCESS))
def test_process_docs_reference_what_exists(path: str) -> None:
    doc = text(path)
    assert len(refs(doc)) >= 15, "the document should point at the mechanisms it describes"
    assert {kind for kind, _ in refs(doc)} >= {"doc", "cmd", "code", "test"}
    assert unresolved(doc) == []
    assert malformed(doc) == []


@pytest.mark.parametrize("path", documents())
def test_no_command_or_route_escapes_the_check(path: str) -> None:
    assert escapes(text(path)) == []


def test_escaped_commands_are_caught() -> None:
    doc = "Run `uv run pytest` or `GET /runs`, then:\n\n```bash\nmake no-such-target\n# a comment\n```\n"
    assert len(escapes(doc)) == 3


def test_every_critical_path_exists() -> None:
    paths = section(text("docs/ai-engineering-standards.md"), "Paths that always need a human")
    items = [line for line in paths.splitlines() if line.startswith("- ")]
    cited = {value for kind, value in refs(paths) if kind in ("dir", "code")}
    assert all(re.search(r"`(dir|code): ", item) for item in items), (
        "every critical path is a checked reference"
    )
    assert cited >= CRITICAL
    assert all(resolve("dir" if (ROOT / v).is_dir() else "code", v) is None for v in cited)


def test_the_template_asks_for_review_trailers() -> None:
    tasks = text("specs/000-template/tasks.md")
    review = [
        line for line in re.split(r"\n(?=- \[)", tasks) if re.match(r"- \[ \] \*\*T\d+\*\* — review", line)
    ]
    assert len(review) == 1
    assert "Review-Accepted: <n>" in review[0] and "Review-Rejected: <n>" in review[0]
    assert "reviewer" in review[0] and "security-reviewer" in review[0]


def test_the_agent_rules_carry_the_metrics_command() -> None:
    assert "scripts/sdlc_metrics.py" in gen_agent_rules.rules()
    for path, rendered in gen_agent_rules.outputs().items():
        assert "scripts/sdlc_metrics.py" in rendered, path
        assert Path(path).read_text(encoding="utf-8") == rendered, f"{path} is out of date"
