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


# docs/spec.md §19: the areas a discovery call covers, and the demo's seven steps in order
DISCOVERY = ["Process", "Data", "Integrations", "Legal limits", "Success metrics", "Token budget"]
QUESTION_HEADER = ["Question", "Why it matters for the design", "Answer"]
DEMO_STEPS = 7
PRESALES = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "docs" / "presales").glob("*.md"))


def table(doc: str, first: str) -> list[dict[str, str]]:
    """The first Markdown table whose header starts with ``first``, as rows keyed by the header's cells."""
    lines = doc.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(f"| {first} |"))
    header = [c.strip() for c in lines[start].strip("|").split("|")]
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(dict(zip(header, (c.strip() for c in line.strip("|").split("|")), strict=True)))
    return rows


def minutes(rows: list[dict[str, str]]) -> int:
    return sum(int(row["Minutes"]) for row in rows)


def test_discovery_covers_every_area() -> None:
    doc = text("docs/presales/discovery-template.md")
    assert headings(doc)[: len(DISCOVERY)] == DISCOVERY
    for area in DISCOVERY:
        body = section(doc, area)
        rows = table(body, "Question")
        assert list(rows[0]) == QUESTION_HEADER, area
        assert len(rows) >= 3, f"{area}: at least three questions"
        assert all(row["Question"].endswith("?") for row in rows), area
        assert all(len(row["Why it matters for the design"].split()) >= 4 for row in rows), (
            f"{area}: every question says why it matters"
        )
    legal = section(doc, "Legal limits").lower()
    assert "residency" in legal
    assert "azure tenant" in legal


def test_the_workshop_takes_two_hours() -> None:
    rows = table(text("docs/presales/workshop-agenda.md"), "Minutes")
    assert minutes(rows) == 120
    assert any(row["Item"] == "Demo" for row in rows)
    assert all(row["Item"] for row in rows)


def test_the_demo_has_seven_steps_in_ten_to_twelve_minutes() -> None:
    doc = text("docs/presales/demo-script.md")
    rows = table(doc, "Step")
    assert [row["Step"].split(".", 1)[0] for row in rows] == [str(n) for n in range(1, DEMO_STEPS + 1)]
    assert 10 <= minutes(rows) <= 12
    for row in rows:
        step = re.search(rf"^### {re.escape(row['Step'])}\n(.*?)(?=^##)", doc + "\n##", re.S | re.M)
        assert step is not None, f"no section for {row['Step']}"
        body = step.group(1)
        for label in ("Show", "Say", "Run", "Fallback"):
            assert re.search(rf"^\*\*{label}:\*\* \S", body, re.M), f"{row['Step']}: no {label}"
        run = re.search(r"^\*\*Run:\*\*(.*?)(?=^\*\*|\Z)", body, re.S | re.M)
        assert run is not None
        assert refs(run.group(1)), f"{row['Step']}: Run names no command or page"
    before = section(doc, "Before you start")
    assert "API_KEY" in before, "the fallbacks start from a missing model key"
    assert "Langfuse" in before, "…or a missing Langfuse"


@pytest.mark.parametrize("path", PRESALES)
def test_presales_docs_reference_what_exists(path: str) -> None:
    doc = text(path)
    assert len(refs(doc)) >= 5
    assert unresolved(doc) == []
    assert malformed(doc) == []


BLUEPRINT_SECTIONS = ["Problem", "Shape", "In this repository", "Reuse", "Tests", "Pitfalls"]
BLUEPRINTS = sorted(
    p.relative_to(ROOT).as_posix()
    for p in (ROOT / "docs" / "blueprints").glob("*.md")
    if p.name != "README.md"
)
LINK = re.compile(r"\]\(([^)#\s]+\.md)\)")


def decision_numbers() -> set[int]:
    return {int(n) for n in re.findall(r"^(\d+)\. ", text("docs/DECISIONS.md"), re.M)}


def test_the_blueprint_index_links_every_blueprint() -> None:
    index = text("docs/blueprints/README.md")
    assert len(BLUEPRINTS) >= 4
    assert set(LINK.findall(index)) == {Path(p).name for p in BLUEPRINTS}
    assert unresolved(index) == []
    assert malformed(index) == []


@pytest.mark.parametrize("path", BLUEPRINTS)
def test_every_blueprint_has_its_sections(path: str) -> None:
    doc = text(path)
    assert headings(doc) == BLUEPRINT_SECTIONS
    pitfalls = [line for line in section(doc, "Pitfalls").splitlines() if line.startswith("- ")]
    assert len(pitfalls) >= 3
    known = decision_numbers()
    for pitfall in pitfalls:
        cited = {int(n) for n in re.findall(r"\(DECISIONS (\d+)\)", pitfall)}
        assert cited, f"a pitfall names the decision it comes from: {pitfall[:60]}"
        assert cited <= known, f"no such entry in docs/DECISIONS.md: {sorted(cited - known)}"


@pytest.mark.parametrize("path", BLUEPRINTS)
def test_blueprints_reference_what_exists(path: str) -> None:
    doc = text(path)
    kinds = {kind for kind, _ in refs(doc)}
    assert kinds >= {"code", "test", "doc"}
    assert refs(section(doc, "In this repository")), "the blueprint points at its implementation"
    assert {kind for kind, _ in refs(section(doc, "Tests"))} == {"test"}
    assert unresolved(doc) == []
    assert malformed(doc) == []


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
