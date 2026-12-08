"""Resolve the references the security, governance and runbook documents write as `` `kind: value` `` (specs/013,
design.md "References"), so a document that names a test, a piece of code, a config key, a table or an audited action
fails a unit test when that thing is renamed or removed.

``resolve(kind, value)`` returns ``None`` when the reference holds and otherwise a sentence saying why not."""

from __future__ import annotations

import ast
import re
import subprocess
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from app.config import ROOT, Settings

KINDS = ("test", "code", "config", "setting", "table", "result", "audit")
REF = re.compile(r"`(" + "|".join(KINDS) + r"): ([^`]+)`")

# A document test cannot prove anything about the code by citing itself.
SELF = frozenset(
    {
        "tests/unit/doc_refs.py",
        "tests/unit/test_doc_refs.py",
        "tests/unit/test_governance_docs.py",
        "tests/unit/test_model_card.py",
    }
)
TS_TEST = re.compile(r"\.(test\.tsx?|e2e\.ts)$")
# it("title", …) / test.describe('title', …) / it.skip(`title`, …): the modifier and the literal title
TS_CALL = re.compile(
    r"\b(?:it|test|describe)(?:\.describe)?(?:\.(\w+))?\(\s*(['\"`])((?:\\.|(?!\2).)*)\2", re.S
)
TS_SKIPPED = {"skip", "todo", "fixme"}
SQL_COMMENT = re.compile(r"--[^\n]*")
CREATE_TABLE = re.compile(r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?(?:\w+\.)?([a-z_][a-z0-9_]*)", re.I)
DROP_TABLE = re.compile(r"\bdrop\s+table\s+(?:if\s+exists\s+)?(?:\w+\.)?([a-z_][a-z0-9_]*)", re.I)


def refs(text: str) -> list[tuple[str, str]]:
    """Every reference in ``text``; a value with a ``<placeholder>`` (a table of the forms) is not one."""
    return [(kind, value.strip()) for kind, value in REF.findall(text) if "<" not in value]


def resolve(kind: str, value: str, root: Path = ROOT) -> str | None:
    resolver = {
        "test": _test,
        "code": _code,
        "config": _config,
        "setting": _setting,
        "table": _table,
        "result": _result,
        "audit": _audit,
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
    path, sep, name = value.partition("::")
    if not sep or not name:
        return "a test reference is <file>::<test>"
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
        re.fullmatch(r"pytest\.mark\.skip(\(.*\))?|pytest\.mark\.skipif\(True\b.*\)", m, re.S) for m in marks
    ):
        return f"{value} is skipped unconditionally"
    return None


def _module_marks(module: ast.Module) -> list[str]:
    marks: list[str] = []
    for node in module.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets
        ):
            value = node.value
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
    found = [mod for mod, _, literal in TS_CALL.findall(full.read_text(encoding="utf-8")) if literal == title]
    if not found:
        return f"{path} has no it/test/describe titled {title!r}"
    if all(mod in TS_SKIPPED for mod in found):
        return f"{path}: {title!r} is skipped"
    return None


# -- code: -------------------------------------------------------------------------------------------------------


def _code(value: str, root: Path) -> str | None:
    path, _, name = value.partition("::")
    full = _file(path, root)
    if isinstance(full, str):
        return full
    if not name:
        return None
    if full.suffix != ".py":
        text = full.read_text(encoding="utf-8")
        return (
            None
            if re.search(rf"(?<![\w$]){re.escape(name)}(?![\w$])", text)
            else f"{path} never names {name}"
        )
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
    if value.lower() in Settings.model_fields or value in provider_envs:
        return None
    return f"{value} is not a setting of app.config.Settings nor a provider key in config/models.yaml"


# -- table: ------------------------------------------------------------------------------------------------------


def _sql_tables(sql: str) -> tuple[set[str], set[str]]:
    sql = SQL_COMMENT.sub("", sql)
    return {t.lower() for t in CREATE_TABLE.findall(sql)}, {t.lower() for t in DROP_TABLE.findall(sql)}


@cache
def tables(root: Path = ROOT) -> frozenset[str]:
    """Every table the system creates: the migrations (less what they drop), the migration ledger app/db.py
    creates, and the installed LangGraph Postgres checkpointer's own tables."""
    from langgraph.checkpoint.postgres.base import BasePostgresSaver

    created: set[str] = set()
    dropped: set[str] = set()
    for path in sorted((root / "db" / "migrations").glob("*.sql")):
        new, gone = _sql_tables(path.read_text(encoding="utf-8"))
        created |= new
        dropped |= gone
    ledger, _ = _sql_tables((root / "app" / "db.py").read_text(encoding="utf-8"))
    checkpointer, _ = _sql_tables("\n".join(BasePostgresSaver.MIGRATIONS))
    return frozenset((created - dropped) | ledger | checkpointer)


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
