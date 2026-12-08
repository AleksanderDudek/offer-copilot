"""Constitution rules that a reading of the imports or the source can prove (specs/013, OWASP LLM05 and LLM06):
graph nodes reach data and the network only through MCP tools, and no UI code puts HTML on a page."""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path

from app.config import ROOT

PROJECT = ("app", "agentkit", "kg", "retrieval", "mcp_servers")
# The sanctioned ways out: model calls (agentkit.llm), MCP tools (the gateway and its client settings) and traces.
SANCTIONED = ("agentkit.llm", "agentkit.mcp", "agentkit.tracing", "app.mcp_client")
# Libraries that open a database connection or a socket, and the project modules that do it for you.
FORBIDDEN = (
    "psycopg",
    "psycopg_pool",
    "asyncpg",
    "sqlalchemy",
    "httpx",
    "requests",
    "aiohttp",
    "urllib.request",
    "urllib3",
    "socket",
    "app.db",
    "app.services",
    "mcp_servers",
)
# DOM properties and React props that parse a string as HTML (React's is the prop named "dangerouslySet…").
HTML_SINK = re.compile(r"\b(innerHTML|outerHTML|insertAdjacentHTML|dangerouslySet\w+|document\.write)\b")


def _within(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def module_file(name: str) -> Path | None:
    base = ROOT.joinpath(*name.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


@cache
def imports_of(name: str) -> frozenset[str]:
    """The modules ``name`` imports (absolute names; ``from x import y`` counts ``x`` and ``x.y``)."""
    path = module_file(name)
    if path is None:
        return frozenset()
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                module = f"{base}.{node.module}" if node.module else base
            else:
                module = node.module or ""
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return frozenset(found)


def reachable_offences(start: str) -> list[str]:
    """``a -> b -> forbidden`` chains from ``start`` through project modules, stopping at the sanctioned ones."""
    offences: list[str] = []
    seen: set[str] = set()
    stack: list[tuple[str, tuple[str, ...]]] = [(start, (start,))]
    while stack:
        name, chain = stack.pop()
        for imported in sorted(imports_of(name)):
            if _within(imported, FORBIDDEN):
                offences.append(" -> ".join((*chain, imported)))
            elif (
                _within(imported, PROJECT)
                and not _within(imported, SANCTIONED)
                and module_file(imported) is not None
                and imported not in seen
            ):
                seen.add(imported)
                stack.append((imported, (*chain, imported)))
    return offences


def graph_modules() -> list[str]:
    return sorted(
        ".".join(p.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        for p in (ROOT / "app" / "graph").rglob("*.py")
    )


def test_graph_nodes_reach_data_and_network_only_through_mcp() -> None:
    offences = [o for m in graph_modules() for o in reachable_offences(m)]
    assert not offences, "graph code reaches a database or the network outside MCP:\n" + "\n".join(offences)


def test_the_import_check_sees_a_forbidden_import_behind_a_helper() -> None:
    assert reachable_offences("app.services.runs"), (
        "app.services.runs uses the database: the check must see it"
    )
    assert any(" -> " in o for o in reachable_offences("app.api.routes.runs")), "a chain through a helper"
    assert not reachable_offences("app.graph.state")


def test_no_ui_code_sets_html() -> None:
    """Offer text and model output are shown as text: no UI file assigns or injects HTML."""
    files = [
        *sorted((ROOT / "app" / "api" / "static").rglob("*.js")),
        *sorted(p for p in (ROOT / "web" / "src").rglob("*") if p.suffix in {".ts", ".tsx"}),
    ]
    assert len(files) > 10
    offenders = [
        f"{p.relative_to(ROOT)}:{n}"
        for p in files
        if not p.name.endswith(".d.ts")
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if HTML_SINK.search(line)
    ]
    assert not offenders, f"UI code that sets HTML: {offenders}"
