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
    "ssl",
    "http.client",
    "websockets",
    "smtplib",
    "ftplib",
    "paramiko",
    "asyncssh",
    "redis",
    "valkey",
    "langchain_postgres",
    "langgraph.checkpoint.postgres",
    # model SDKs: a model is called through agentkit.llm (sanctioned), never a provider client of its own
    "anthropic",
    "openai",
    "google.genai",
    "google.generativeai",
    "langchain_anthropic",
    "langchain_openai",
    "langchain_google_genai",
    "langchain_ollama",
    "ollama",
    # cloud SDKs: Azure services are reached through mcp-profile-kb, mcp-offers or agentkit.llm, never by a node
    "azure",
    "retrieval.azure",
    "app.db",
    "app.services",
    "mcp_servers",
)
# Calls that load a module by a name computed at run time (the import check cannot follow them) or open a file.
DYNAMIC = re.compile(r"^(importlib\.import_module|__import__|importlib\.util\.\w+|open|io\.open)$")
FILE_READS = {"read_text", "read_bytes", "open"}
# DOM properties, React props and libraries that parse a string as HTML (React's is the prop "dangerouslySet…").
HTML_SINK = re.compile(
    r"\b(innerHTML|outerHTML|insertAdjacentHTML|dangerouslySet\w+|document\.write(?:ln)?|srcdoc|srcDoc"
    r"|createContextualFragment|setHTMLUnsafe|setHTML|parseFromString|rehype-raw|allowDangerousHtml)\b"
    r"|\[\s*[\"'`](inner|outer)"
)
UI_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".html"}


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


def project_modules() -> list[str]:
    return sorted(
        ".".join(p.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        for package in (*PROJECT, "scripts", "evals")
        for p in (ROOT / package).rglob("*.py")
        if "results" not in p.parts
    )


# The only modules that may import an Azure SDK (specs/015 AC15): the adapters, and the Entra ID token provider of
# the model layer (inside a function, so agentkit loads no Azure module unless an Azure model is built).
AZURE_IMPORTERS = ("retrieval.azure", "agentkit.llm.provider_features")


def test_azure_sdks_are_imported_only_by_the_adapters() -> None:
    offenders = [
        f"{m} imports {i}"
        for m in project_modules()
        if not _within(m, AZURE_IMPORTERS)
        for i in sorted(imports_of(m))
        if _within(i, ("azure",))
    ]
    assert not offenders, offenders


def test_provider_features_imports_azure_only_inside_a_function() -> None:
    tree = ast.parse((ROOT / "agentkit" / "llm" / "provider_features.py").read_text(encoding="utf-8"))
    top = [n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)]
    names = [a.name for n in top if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in top if isinstance(n, ast.ImportFrom)]
    assert not [n for n in names if _within(n, ("azure",))]


def test_graph_nodes_reach_data_and_network_only_through_mcp() -> None:
    offences = [o for m in graph_modules() for o in reachable_offences(m)]
    assert not offences, "graph code reaches a database or the network outside MCP:\n" + "\n".join(offences)


def runtime_loads(path: Path) -> list[str]:
    """``line: call`` for every call in ``path`` that imports by a computed name or reads a file directly."""
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        func = ast.unparse(node.func)
        attr = node.func.attr if isinstance(node.func, ast.Attribute) else None
        if DYNAMIC.match(func) or attr in FILE_READS:
            out.append(f"{node.lineno}: {func}")
    return out


def test_graph_code_loads_no_module_and_reads_no_file_by_itself() -> None:
    """The import walk cannot see ``importlib.import_module("psycopg")``; graph code reads files only through the
    sanctioned helpers (prompts through agentkit.prompts, profile documents through MCP)."""
    offences = [
        f"{p.relative_to(ROOT)}:{hit}"
        for p in sorted((ROOT / "app" / "graph").rglob("*.py"))
        for hit in runtime_loads(p)
    ]
    assert not offences, f"graph code loading modules or files itself: {offences}"


def test_the_runtime_check_sees_dynamic_imports_and_file_reads(tmp_path: Path) -> None:
    sneaky = tmp_path / "node.py"
    sneaky.write_text(
        "import importlib\nfrom pathlib import Path\n"
        "db = importlib.import_module('psy' + 'copg')\nmod = __import__('httpx')\n"
        "cv = Path('data/profile/cv.md').read_text()\nraw = open('x').read()\n"
    )
    assert len(runtime_loads(sneaky)) == 4


def test_the_import_check_sees_a_forbidden_import_behind_a_helper() -> None:
    assert reachable_offences("app.services.runs"), (
        "app.services.runs uses the database: the check must see it"
    )
    assert any(" -> " in o for o in reachable_offences("app.api.routes.runs")), "a chain through a helper"
    assert not reachable_offences("app.graph.state")


def test_no_ui_code_sets_html() -> None:
    """Offer text and model output are shown as text: no UI file assigns or injects HTML."""
    files = [
        *sorted(p for p in (ROOT / "app" / "api" / "static").rglob("*") if p.suffix in UI_SUFFIXES),
        *sorted(p for p in (ROOT / "web" / "src").rglob("*") if p.suffix in UI_SUFFIXES),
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


def test_the_sink_check_sees_each_kind_of_html_sink() -> None:
    sinks = [
        "el.innerHTML = s",
        "document.writeln(s)",
        "<iframe srcDoc={s} />",
        "range.createContextualFragment(s)",
        "el.setHTMLUnsafe(s)",
        "new DOMParser().parseFromString(s, 'text/html')",
        "import rehypeRaw from 'rehype-raw'",
        "<Markdown allowDangerousHtml />",
        "el['inner' + 'HTML'] = s",
    ]
    assert all(HTML_SINK.search(s) for s in sinks), [s for s in sinks if not HTML_SINK.search(s)]
    assert not HTML_SINK.search("el.textContent = s; const inner = 1")
