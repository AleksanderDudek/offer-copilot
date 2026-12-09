"""Resolve the references the security, governance and runbook documents write as `` `kind: value` `` (specs/013,
design.md "References"), so a document that names a test, a piece of code, a config key, a table or an audited action
fails a unit test when that thing is renamed or removed. The SDLC, presales and blueprint documents (specs/016) add
commands (``cmd:``), routes (``route:``) and directories (``dir:``).

``resolve(kind, value)`` returns ``None`` when the reference holds and otherwise a sentence saying why not."""

from __future__ import annotations

import ast
import importlib.machinery
import json
import re
import shlex
import subprocess
import sys
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from app.config import ROOT, Settings
from retrieval.azure.settings import AzureSettings
from retrieval.config import RetrievalEnv

KINDS = ("test", "code", "config", "setting", "table", "result", "audit", "doc", "cmd", "route", "dir")
REF = re.compile(r"`(" + "|".join(KINDS) + r"): ([^`]+)`")
# a placeholder in a table of the forms, `test: <file>::<test>`: nothing but <names> and path punctuation
PLACEHOLDER = re.compile(r"<[^<>`]+>")
# any inline code span whose head looks like a reference kind (`tests: …`, `test:x`, `Code: …`)
SPAN = re.compile(r"`([^`\n]+)`")
HEAD = re.compile(r"^\s*([A-Za-z]+)\s*:")
RESULT_DIRS = ("evals/results/", "evals/baseline/")

# A document test cannot prove anything about the code by citing itself.
SELF = frozenset(
    {
        "tests/unit/doc_refs.py",
        "tests/unit/test_doc_refs.py",
        "tests/unit/test_governance_docs.py",
        "tests/unit/test_model_card.py",
        "tests/unit/test_sdlc_docs.py",
    }
)
TS_TEST = re.compile(r"\.(test\.tsx?|e2e\.ts)$")
# it("title", …) / test.describe('title', …) / it.skip(`title`, …): the modifier and the literal title
TS_CALL = re.compile(
    r"(?<![\w.$])(it|test|describe)(\.describe)?(?:\.(\w+))?\(\s*(['\"`])((?:\\.|(?!\4).)*)\4", re.S
)
# a test whose body starts by skipping itself: test.skip() / it.skip(true, …)
TS_SELF_SKIP = re.compile(r"^(?:test|it)\.skip\(\s*(?:\)|true\b)")
TS_SKIPPED = {"skip", "todo", "fixme"}
SQL_COMMENT = re.compile(r"--[^\n]*")


def ts_decl(name: str) -> re.Pattern[str]:
    """A TypeScript declaration of ``name``: a function, class, interface, type, enum or variable."""
    return re.compile(
        rf"\b(?:function\*?|class|interface|type|enum|const|let|var)\s+{re.escape(name)}(?![\w$])"
    )


SQL_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_IDENT = r"(?:\w+\.)?[a-z_][a-z0-9_]*"
DDL = re.compile(
    rf"\b(create|drop)\s+table\s+(?:if\s+(?:not\s+)?exists\s+)?({_IDENT}(?:\s*,\s*{_IDENT})*)", re.I
)
# DDL the table list cannot follow: teach _sql_tables before a migration uses it
UNSUPPORTED_DDL = re.compile(
    r"\balter\s+table\s+(?:if\s+exists\s+)?\S+\s+rename\s+to\b"
    r"|\bcreate\s+(?:unlogged|temp|temporary|global|local)\s+(?:temp\s+|temporary\s+)?table\b"
    r"|\b(?:create|drop)\s+table\s+(?:if\s+(?:not\s+)?exists\s+)?(?:\w+\.)?\"",
    re.I,
)


def _placeholder(value: str) -> bool:
    """Only ``<names>`` and the punctuation between them (``<file>::<test>``): a real name with ``<x>`` appended is a
    reference, checked like any other."""
    return "<" in value and re.fullmatch(r"[./:#*\s-]*", PLACEHOLDER.sub("", value.strip())) is not None


def refs(text: str) -> list[tuple[str, str]]:
    """Every reference in ``text``; a placeholder (``test: <file>::<test>`` in a table of the forms) is not one.
    A title that merely contains ``<b>`` is a reference and is checked."""
    return [(kind, value.strip()) for kind, value in REF.findall(text) if not _placeholder(value)]


def malformed(text: str, kinds: tuple[str, ...] = KINDS) -> list[str]:
    """Inline code that looks like a reference but is not one the resolver reads (``tests: …``, ``test:x``,
    ``Code: …``, a bare ``code:``): it would never be checked, so the document test refuses it. ``kinds`` lets the
    runbooks, which name signals of their own kinds, use the same rule."""
    form = re.compile(r"(" + "|".join(kinds) + r"): \S.*")
    out = []
    for span in SPAN.findall(text):
        head = HEAD.match(span)
        if head is None:
            continue
        word = head.group(1).lower()
        if word not in kinds and word.rstrip("s") not in kinds:
            continue
        if not form.fullmatch(span):
            out.append(f"`{span}`")
    return out


def resolve(kind: str, value: str, root: Path = ROOT) -> str | None:
    resolver = {
        "doc": _doc,
        "test": _test,
        "code": _code,
        "config": _config,
        "setting": _setting,
        "table": _table,
        "result": _result,
        "audit": _audit,
        "cmd": _cmd,
        "route": _route,
        "dir": _dir,
    }.get(kind)
    if resolver is None:
        return f"unknown reference kind {kind!r}"
    return resolver(value, root)


def unresolved(text: str, root: Path = ROOT) -> list[str]:
    """``kind: value — why`` for every reference in ``text`` that does not hold."""
    return [f"{k}: {v} — {why}" for k, v in refs(text) if (why := resolve(k, v, root)) is not None]


# -- files -----------------------------------------------------------------------------------------------------


def _file(path: str, root: Path) -> Path | str:
    """The file at a repository-relative ``path``, or why it is not one."""
    rel = Path(path)
    if rel.is_absolute() or ".." in rel.parts:
        return f"{path} is not a path inside the repository"
    full = root / rel
    if not full.is_file():
        return f"{path} does not exist"
    return full


@cache
def _module(full: Path) -> ast.Module:
    return ast.parse(full.read_text(encoding="utf-8"), filename=str(full))


def _defined(body: list[ast.stmt]) -> dict[str, ast.stmt]:
    """Names a module or class body defines itself (functions, classes, assignments), not ones it imports."""
    names: dict[str, ast.stmt] = {}
    for node in body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names[node.name] = node
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names[target.id] = node
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names[node.target.id] = node
    return names


# -- test: -------------------------------------------------------------------------------------------------------


def _test(value: str, root: Path) -> str | None:
    raw, sep, name = value.partition("::")
    if not sep or not name:
        return "a test reference is <file>::<test>"
    path = Path(raw).as_posix()  # tests/unit/./x.py and tests//unit/x.py are tests/unit/x.py
    if path in SELF:
        return f"{path} is a document test: cite the test that proves the mechanism"
    if path.startswith("web/"):
        return _ts_test(path, name, root)
    if not (path.startswith("tests/") and re.fullmatch(r"test_\w+\.py", Path(path).name)):
        return f"{path} is not a test module (tests/**/test_*.py or web/**/*.test.ts(x) / *.e2e.ts)"
    full = _file(path, root)
    if isinstance(full, str):
        return full
    module = _module(full)
    parts = name.split("::")
    if len(parts) > 2:
        return f"{name} is nested too deep: cite <function> or <Class>::<method>"
    marks = _module_marks(module)
    body = module.body
    if len(parts) == 2:
        cls = _defined(body).get(parts[0])
        if not isinstance(cls, ast.ClassDef) or not parts[0].startswith("Test"):
            return f"{path} defines no test class {parts[0]} at module level"
        marks += [ast.unparse(d) for d in cls.decorator_list]
        body = cls.body
    fn = _defined(body).get(parts[-1])
    if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) or not fn.name.startswith("test_"):
        return f"{path} defines no test {name} at module level (renamed, nested or not a test_ function?)"
    marks += [ast.unparse(d) for d in fn.decorator_list]
    if any(re.search(r"\bmark\.live\b", m) for m in marks):
        return f"{value} is a live test: it does not run in CI"
    if any(
        re.fullmatch(r"pytest\.mark\.skip(\(.*\))?|pytest\.mark\.skipif\(True\b.*\)", m, re.S)
        or re.fullmatch(r"pytest\.mark\.xfail\(.*\brun\s*=\s*False\b.*\)", m, re.S)
        for m in marks
    ) or _skips_itself(fn):
        return f"{value} is skipped unconditionally"
    return None


def _skips_itself(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """The body's first statement (after a docstring) is ``pytest.skip(...)``."""
    body = [
        s
        for s in fn.body
        if not (
            isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and isinstance(s.value.value, str)
        )
    ]
    first = body[0] if body else None
    return (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Call)
        and ast.unparse(first.value.func) == "pytest.skip"
    )


_DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def _importable(name: str, root: Path = ROOT) -> bool:
    """Whether ``name`` would import, found one segment at a time without importing anything: ``find_spec`` of a
    dotted name imports its parent packages, which would run a document's choice of code during a test."""
    if not _DOTTED.fullmatch(name):
        return False
    if name in sys.builtin_module_names:
        return True
    path: list[str] | None = [str(root), *sys.path]
    for part in name.split("."):
        spec = importlib.machinery.PathFinder.find_spec(part, path) if path is not None else None
        if spec is None:
            return False
        path = list(spec.submodule_search_locations or []) or None
    return True


def _module_marks(module: ast.Module) -> list[str]:
    marks: list[str] = []
    for node in module.body:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        value = node.value if isinstance(node, ast.Assign | ast.AnnAssign | ast.Expr) else None
        if (
            isinstance(value, ast.Call)
            and ast.unparse(value.func) == "pytest.importorskip"
            and not (
                value.args
                and isinstance(value.args[0], ast.Constant)
                and isinstance(value.args[0].value, str)
                and _importable(value.args[0].value)
            )
        ):
            marks.append("pytest.mark.skip")  # the module skips itself: what it imports is not installed
        elif any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets) and value is not None:
            items = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
            marks += [ast.unparse(i) for i in items]
        elif (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "pytest.skip"
        ):
            marks.append("pytest.mark.skip")  # a module that skips itself at import
    return marks


def _ts_test(path: str, title: str, root: Path) -> str | None:
    if not TS_TEST.search(path):
        return f"{path} is not a Vitest or Playwright test file (*.test.ts(x), *.e2e.ts)"
    full = _file(path, root)
    if isinstance(full, str):
        return full
    found = [skipped for literal, skipped in ts_calls(full.read_text(encoding="utf-8")) if literal == title]
    if not found:
        return f"{path} has no it/test/describe titled {title!r}"
    if all(found):
        return f"{path}: {title!r} is skipped"
    return None


def _ts_code(src: str) -> str:
    """``src`` with comments blanked (strings kept, line breaks kept): a commented-out test is not a test."""
    out: list[str] = []
    i, n, quote = 0, len(src), ""
    while i < n:
        c = src[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if c == quote:
                quote = ""
            i += 1
        elif c in "\"'`":
            quote = c
            out.append(c)
            i += 1
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            end = n if j < 0 else j + 2
            out.append("\n" * src.count("\n", i, end))
            i = end
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _close(src: str, start: int) -> int:
    """Index of the parenthesis closing the one at ``start`` (strings skipped); ``len(src)`` if unclosed."""
    depth, i, quote = 0, start, ""
    while i < len(src):
        c = src[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "\"'`":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(src)


def ts_calls(src: str) -> list[tuple[str, bool]]:
    """(title, skipped) for every it/test/describe call: skipped by its own modifier (.skip/.todo/.fixme), by an
    enclosing skipped describe, or by a body that starts with ``test.skip()``."""
    code = _ts_code(src)
    calls = []
    for m in TS_CALL.finditer(code):
        open_at = code.index("(", m.start())
        end = _close(code, open_at)
        is_describe = m.group(1) == "describe" or bool(m.group(2))
        body = code.find("{", m.end(), end)
        self_skip = body >= 0 and bool(TS_SELF_SKIP.match(code[body + 1 : end].lstrip()))
        calls.append((m.group(5), m.start(), end, is_describe, m.group(3) in TS_SKIPPED or self_skip))
    skipped_spans = [(s, e) for _, s, e, describe, skip in calls if describe and skip]
    return [
        (title, skip or any(s < start < e for s, e in skipped_spans)) for title, start, _, _, skip in calls
    ]


# -- code: -------------------------------------------------------------------------------------------------------


def _code(value: str, root: Path) -> str | None:
    path, _, name = value.partition("::")
    full = _file(path, root)
    if isinstance(full, str):
        return full
    if full.suffix == ".md" and not path.startswith("prompts/"):  # a prompt is versioned code (constitution)
        return f"{path} is a document, not code: cite it with doc: (it does not count as a mechanism)"
    if not name:
        return None
    if full.suffix != ".py":
        if full.suffix not in (".ts", ".tsx"):
            return f"{path}: cite a name only in Python or TypeScript code; cite the file alone"
        code = _ts_code(full.read_text(encoding="utf-8"))  # a name in a comment is not a definition
        return None if ts_decl(name).search(code) else f"{path} never declares {name}"
    owner, dot, member = name.partition(".")
    top = _defined(_module(full).body)
    if owner not in top:
        return f"{path} does not define {owner} at module level (renamed, nested or only imported?)"
    if not dot:
        return None
    cls = top[owner]
    if not isinstance(cls, ast.ClassDef) or member not in _defined(cls.body):
        return f"{path} has no {name}"
    return None


# -- config: and setting: (shared with the runbooks) --------------------------------------------------------------


@cache
def _yaml(full: Path) -> Any:
    return yaml.safe_load(full.read_text(encoding="utf-8"))


def _config(value: str, root: Path) -> str | None:
    path, sep, dotted = value.partition("#")
    full = _file(path, root)
    if isinstance(full, str):
        return full
    if not sep or not dotted:
        return "a config reference is <file>#<dotted.key>"
    node: Any = _yaml(full)
    for key in dotted.split("."):
        if not isinstance(node, dict) or key not in node:
            return f"{path} has no key {dotted}"
        node = node[key]
    return None


def _setting(value: str, root: Path) -> str | None:
    models = _yaml(root / "config" / "models.yaml")
    provider_envs = {
        env
        for p in models["providers"].values()
        for env in (p.get("api_key_env"), p.get("base_url_env"))
        if env
    }
    # the Azure adapters' settings and retrieval.yaml's environment overrides are read the same way (specs/015)
    fields = {*Settings.model_fields, *AzureSettings.model_fields, *RetrievalEnv.model_fields}
    if value.lower() in fields or value in provider_envs:
        return None
    return (
        f"{value} is not a setting of app.config.Settings, AzureSettings or RetrievalEnv nor a provider key in "
        "config/models.yaml"
    )


# -- table: ------------------------------------------------------------------------------------------------------


def _sql_tables(sql: str, where: str = "SQL") -> list[tuple[str, str]]:
    """``(create|drop, table)`` in statement order. DDL the list cannot follow (a rename, an unlogged or temporary
    table, a quoted name) raises, so a migration that uses it updates this first."""
    sql = SQL_BLOCK_COMMENT.sub("", SQL_COMMENT.sub("", sql))
    if bad := UNSUPPORTED_DDL.search(sql):
        raise ValueError(f"{where}: tests/unit/doc_refs.py cannot follow {bad.group(0)!r}; teach _sql_tables")
    return [
        (op.lower(), name.strip().rpartition(".")[2].lower())
        for op, names in DDL.findall(sql)
        for name in names.split(",")
    ]


@cache
def tables(root: Path = ROOT) -> frozenset[str]:
    """Every table the system creates: the migrations (less what they drop), the migration ledger app/db.py
    creates, and the installed LangGraph Postgres checkpointer's own tables."""
    from langgraph.checkpoint.postgres.base import BasePostgresSaver

    live: set[str] = set()
    for path in sorted((root / "db" / "migrations").glob("*.sql")):
        for op, table in _sql_tables(path.read_text(encoding="utf-8"), path.name):
            if op == "create":
                live.add(table)
            else:
                live.discard(table)  # dropped; a later migration may create it again
    ledger = {
        t for op, t in _sql_tables((root / "app" / "db.py").read_text(encoding="utf-8")) if op == "create"
    }
    checkpointer = {t for op, t in _sql_tables("\n".join(BasePostgresSaver.MIGRATIONS)) if op == "create"}
    return frozenset(live | ledger | checkpointer)


def _table(value: str, root: Path) -> str | None:
    return (
        None
        if value in tables(root)
        else f"no migration, app/db.py or the checkpointer creates table {value}"
    )


# -- result: -----------------------------------------------------------------------------------------------------


def _result(value: str, root: Path) -> str | None:
    if "private" in Path(value).parts:
        return f"{value} is a private result: it is git-ignored and nobody else can check it"
    if not (value.startswith(RESULT_DIRS) and value.endswith(".json")):
        return f"{value} is not an evaluation result ({' or '.join(RESULT_DIRS)}*.json)"
    full = _file(value, root)
    if isinstance(full, str):
        return full
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", value], cwd=root, capture_output=True, check=False
    )
    return None if tracked.returncode == 0 else f"{value} is not committed"


# -- audit: ------------------------------------------------------------------------------------------------------


@cache
def audit_writes(root: Path = ROOT) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Every action string passed to ``AuditEntry(action=…)`` in app/ and mcp_servers/, with the files that write
    it, and ``path:line`` for each call whose action is not a literal (it cannot be catalogued)."""
    writers: dict[str, set[str]] = {}
    unreadable: list[str] = []
    for package in ("app", "mcp_servers"):
        for path in sorted((root / package).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            for node in ast.walk(_module(path)):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
                if called != "AuditEntry":
                    continue
                for kw in node.keywords:
                    if kw.arg != "action":
                        continue
                    found = _strings(kw.value)
                    if found is None:
                        unreadable.append(f"{rel}:{node.lineno}")
                    for action in found or ():
                        writers.setdefault(action, set()).add(rel)
    return {a: tuple(sorted(p)) for a, p in sorted(writers.items())}, tuple(unreadable)


def _strings(expr: ast.expr) -> list[str] | None:
    """The literal strings an action expression can take (both branches of ``a if c else b``), or ``None`` when it
    can take a value that is not written in the code (a name, a call, an f-string)."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return [expr.value]
    if isinstance(expr, ast.IfExp):
        body, orelse = _strings(expr.body), _strings(expr.orelse)
        return None if body is None or orelse is None else body + orelse
    return None


def _audit(value: str, root: Path) -> str | None:
    actions, _ = audit_writes(root)
    return None if value in actions else f"no AuditEntry in app/ or mcp_servers/ writes action {value}"


# -- doc: ------------------------------------------------------------------------------------------------------


def _doc(value: str, root: Path) -> str | None:
    """A document (an ADR, another page): it must exist, but it proves nothing about the code."""
    path = value.partition("#")[0]
    full = _file(path, root)
    if isinstance(full, str):
        return full
    return None if full.suffix == ".md" else f"{path} is not a Markdown document"


# -- cmd: ------------------------------------------------------------------------------------------------------

UV_TOOLS = frozenset({"pytest", "ruff", "mypy", "uvicorn"})
PNPM_BUILTINS = frozenset({"install", "i"})


def _cmd(value: str, root: Path) -> str | None:
    """A shell command a document tells the reader to run: each part of an ``&&`` chain must be one this check
    knows, naming things that exist (specs/016 design.md "References in the documents")."""
    for part in value.split("&&"):
        try:
            words = shlex.split(part)
        except ValueError as exc:
            return f"{part.strip()!r} does not parse as a command ({exc})"
        if words[:1] == ["cd"]:
            if len(words) != 2 or not (root / words[1]).is_dir():
                return f"{part.strip()!r}: no such directory"
            continue
        if (why := _one_command(words, root)) is not None:
            return why
    return None


def _one_command(words: list[str], root: Path) -> str | None:
    if not words:
        return "an empty command"
    if words[0] in ("git", "gh"):
        return None  # the tools' own commands, not the repository's
    if words[:3] == ["uv", "run", "python"]:
        return _python(words[3:], root)
    if words[:2] == ["uv", "run"] and len(words) > 2:
        return _uv_tool(words[2], words[3:], root)
    if words[0] == "make":
        targets = set(re.findall(r"^([\w.-]+):", (root / "Makefile").read_text(encoding="utf-8"), re.M))
        missing = [w for w in words[1:] if not w.startswith("-") and "=" not in w and w not in targets]
        return f"the Makefile has no target {', '.join(missing)}" if missing else None
    if words[:2] == ["docker", "compose"]:
        return _compose(words[2:], root)
    if words[0] == "pnpm" and len(words) > 1:
        scripts = json.loads((root / "web" / "package.json").read_text(encoding="utf-8")).get("scripts", {})
        name = words[2] if words[1] == "run" and len(words) > 2 else words[1]
        return None if name in scripts or name in PNPM_BUILTINS else f"web/package.json has no script {name}"
    return f"{' '.join(words[:3])!r} is not a command the reference check knows"


def _python(args: list[str], root: Path) -> str | None:
    if args[:1] == ["-m"]:
        module = args[1] if len(args) > 1 else ""
        return None if module and _importable(module, root) else f"no module {module!r} to run with -m"
    if not args:
        return "uv run python needs a script"
    full = _file(args[0], root)
    if isinstance(full, str):
        return full
    text = full.read_text(encoding="utf-8")
    flags = [w.split("=", 1)[0] for w in args[1:] if w.startswith("--")]
    missing = [f for f in flags if f'"{f}"' not in text and f"'{f}'" not in text]
    if missing:
        return f"{args[0]} declares no option {', '.join(missing)}"
    choices = _choices(text)
    words = args[1:]
    for i, word in enumerate(words):
        flag, eq, value = word.partition("=")
        if flag in choices:
            value = value if eq else (words[i + 1] if i + 1 < len(words) else "")
            if value not in choices[flag]:
                return f"{args[0]} {flag} takes {' or '.join(choices[flag])}, not {value!r}"
    return None


def _choices(text: str) -> dict[str, list[str]]:
    """The options of a script's ``add_argument(..., choices=[...])`` calls whose choices are written out, and
    those choices: a reference that gives such an option a value argparse would refuse does not hold."""
    out: dict[str, list[str]] = {}
    for node in ast.walk(ast.parse(text)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "add_argument":
            continue
        for kw in node.keywords:
            listed = kw.value.elts if isinstance(kw.value, ast.List | ast.Tuple) else None
            if kw.arg != "choices" or listed is None:
                continue
            if not all(isinstance(e, ast.Constant) for e in listed):
                continue
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("-"):
                    out[arg.value] = [str(e.value) for e in listed if isinstance(e, ast.Constant)]
    return out


def _uv_tool(tool: str, args: list[str], root: Path) -> str | None:
    if tool not in UV_TOOLS:
        return f"uv run {tool} is not a tool the reference check knows"
    if tool == "uvicorn":
        target = next((a for a in args if not a.startswith("-")), "")
        module, _, attr = target.partition(":")
        return (
            _code(f"{module.replace('.', '/')}.py::{attr}", root)
            if attr
            else f"uvicorn needs module:app, got {target!r}"
        )
    for arg in args:
        path = arg.split("::", 1)[0]
        if not arg.startswith("-") and "/" in path and not (root / path).exists():
            return f"{path} does not exist"
    return None


def _compose(args: list[str], root: Path) -> str | None:
    file, profiles, rest = "docker-compose.yml", [], list(args)
    while rest and rest[0] in ("-f", "--file", "--profile"):
        if len(rest) < 2:
            return f"{rest[0]} needs a value"
        if rest[0] == "--profile":
            profiles.append(rest[1])
        else:
            file = rest[1]
        rest = rest[2:]
    full = _file(file, root)
    if isinstance(full, str):
        return full
    if not rest:
        return "docker compose needs a command (up, down, …)"
    services = _yaml(full).get("services") or {}
    known = {p for s in services.values() for p in (s or {}).get("profiles", [])}
    bad_profiles = [p for p in profiles if p not in known]
    if bad_profiles:
        return f"{file} has no profile {', '.join(bad_profiles)}"
    named = [w for w in rest[1:] if not w.startswith("-")]
    missing = [s for s in named if s not in services]
    return f"{file} has no service {', '.join(missing)}" if missing else None


# -- route: ----------------------------------------------------------------------------------------------------

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_PARAM = re.compile(r"^(\{[^}]+\}|\[[^\]]+\])$")


def _same_path(a: str, b: str) -> bool:
    """Equal paths, a parameter segment (``{id}``, ``[id]``) matching any parameter in the same position."""
    sa, sb = a.strip("/").split("/"), b.strip("/").split("/")
    return len(sa) == len(sb) and all(
        x == y or (_PARAM.match(x) and _PARAM.match(y)) for x, y in zip(sa, sb, strict=True)
    )


def web_pages(root: Path) -> list[str]:
    """The UI's pages: ``web/src/app/**/page.tsx``, route groups ``(x)`` left out."""
    app = root / "web" / "src" / "app"
    pages = []
    for page in sorted(app.rglob("page.tsx")):
        parts = [p for p in page.parent.relative_to(app).parts if not (p.startswith("(") and p.endswith(")"))]
        pages.append("/" + "/".join(parts))
    return pages


def _route(value: str, root: Path) -> str | None:
    method, _, path = value.partition(" ") if value.split(" ", 1)[0] in METHODS else ("", "", value)
    path = path.strip().split("?", 1)[0]
    if not path.startswith("/"):
        return "a route is [METHOD] /path"
    if not method:
        return None if any(_same_path(path, p) for p in web_pages(root)) else f"no page {path} in web/src/app"
    api = json.loads((root / "web" / "openapi.json").read_text(encoding="utf-8")).get("paths", {})
    for known, ops in api.items():
        if _same_path(path, known) and method.lower() in ops:
            return None
    return f"the API (web/openapi.json) has no {method} {path}"


# -- dir: ------------------------------------------------------------------------------------------------------


def _dir(value: str, root: Path) -> str | None:
    rel = Path(value)
    if rel.is_absolute() or ".." in rel.parts:
        return f"{value} is not a path inside the repository"
    return None if (root / rel).is_dir() else f"{value} is not a directory"
