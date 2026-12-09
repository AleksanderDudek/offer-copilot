"""specs/013: the reference resolver behind the governance documents and the runbooks. A good reference of each kind
holds; a renamed, nested, live, skipped, self-citing or missing one fails with a sentence saying why."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.doc_refs import audit_writes, malformed, refs, resolve, tables, unresolved


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("test", "tests/unit/test_runbooks.py::test_the_index_links_every_runbook"),
        ("test", "tests/unit/test_mcp_validation.py::test_same_outcome_and_message_as_the_sdk"),
        ("test", "web/src/components/Markdown.test.tsx::drops raw HTML, inline and block"),
        ("test", "web/src/components/Markdown.test.tsx::Markdown"),
        ("test", "web/e2e/flow.e2e.ts::paste an offer, edit the message, approve, find it in the tracker"),
        ("code", "agentkit/context/isolation.py"),
        ("code", "agentkit/context/isolation.py::neutralize"),
        ("code", "app/services/runs.py::RunManager.delete"),
        ("code", "app/guardrails/config.py::PiiConfig.skip_providers"),
        ("code", "web/src/components/Markdown.tsx::Markdown"),
        ("code", "prompts/writing/v1.md"),  # a prompt is versioned code
        ("doc", "docs/adr/0001-mcp-only-data-access.md"),
        ("doc", "docs/governance/risk-register.md#r4-prompt-injection"),
        ("config", "config/guardrails.yaml#input.max_offer_chars"),
        ("setting", "RETENTION_DAYS"),
        ("setting", "ANTHROPIC_API_KEY"),
        ("setting", "AZURE_SEARCH_ENDPOINT"),  # retrieval/azure/settings.py
        ("setting", "RETRIEVAL_BACKEND"),  # an override of config/retrieval.yaml
        ("setting", "AZURE_AI_ENDPOINT"),  # the azure provider's base_url_env
        ("table", "audit_log"),
        ("table", "schema_migrations"),
        ("table", "checkpoint_blobs"),
        ("result", "evals/baseline/golden.json"),
        ("audit", "run.created"),
        ("audit", "application.status_changed"),
    ],
)
def test_a_good_reference_holds(kind: str, value: str) -> None:
    assert resolve(kind, value) is None


@pytest.mark.parametrize(
    ("kind", "value", "why"),
    [
        ("test", "tests/unit/test_runbooks.py::test_renamed_away", "defines no test"),
        ("test", "tests/unit/test_mcp_validation.py::list_tools", "defines no test"),  # nested in a test
        ("test", "tests/live/test_providers.py::test_claude_structured_extraction", "live test"),
        ("test", "app/config.py::Settings", "not a test module"),
        ("test", "tests/unit/test_doc_refs.py::test_a_good_reference_holds", "document test"),
        ("test", "tests/unit/test_governance_docs.py::test_anything", "document test"),
        ("test", "./tests/unit/test_governance_docs.py::test_anything", "document test"),
        ("test", "tests/unit/./test_doc_refs.py::test_a_good_reference_holds", "document test"),
        ("test", "tests/unit/test_nowhere.py::test_x", "does not exist"),
        ("test", "tests/unit/test_runbooks.py", "<file>::<test>"),
        ("test", "web/src/components/Markdown.test.tsx::drops raw HTML", "no it/test/describe titled"),
        ("test", "web/src/components/Markdown.tsx::Markdown", "not a Vitest or Playwright test file"),
        ("code", "app/graph/nodes/common.py::Pseudonymizer", "only imported"),  # imported, defined elsewhere
        ("code", "app/services/runs.py::RunManager.no_such_method", "has no RunManager.no_such_method"),
        ("code", "app/services/runs.py::no_such_function", "does not define"),
        ("code", "web/src/components/Markdown.tsx::NoSuchComponent", "never declares"),
        (
            "code",
            "web/src/components/Markdown.tsx::safeHref",
            "never declares",
        ),  # imported, used, not declared
        ("code", "config/models.yaml::tasks", "cite the file alone"),
        ("code", "../outside.py", "not a path inside the repository"),
        ("code", "/etc/hosts", "not a path inside the repository"),
        ("code", "docs/spec.md", "is a document, not code"),
        ("doc", "app/config.py", "not a Markdown document"),
        ("doc", "docs/no-such-page.md", "does not exist"),
        ("config", "config/guardrails.yaml#input.no_such_key", "has no key"),
        ("config", "config/guardrails.yaml", "<file>#<dotted.key>"),
        ("setting", "NO_SUCH_SETTING", "not a setting"),
        ("table", "no_such_table", "creates table"),
        ("result", "evals/results/private/mine.json", "private result"),
        ("result", "evals/results/no-such-result.json", "does not exist"),
        ("result", "README.md", "not an evaluation result"),
        ("result", "evals/golden/offers.json", "not an evaluation result"),
        ("audit", "run.exploded", "writes action"),
        ("nope", "x", "unknown reference kind"),
    ],
)
def test_a_broken_reference_says_why(kind: str, value: str, why: str) -> None:
    message = resolve(kind, value)
    assert message is not None and why in message, message


def test_placeholders_are_not_references_and_failures_are_listed() -> None:
    text = "`test: <path>::<function>` `table: runs` `table: gone` `audit: run.created` `code: x.py`"
    assert refs(text) == [("table", "runs"), ("table", "gone"), ("audit", "run.created"), ("code", "x.py")]
    # a title that contains markup is a reference to check, not a placeholder
    assert refs("`test: web/src/a.test.tsx::renders <b> as text`") == [
        ("test", "web/src/a.test.tsx::renders <b> as text")
    ]
    # a real reference with a placeholder appended is still a reference, and still checked
    assert refs("`test: tests/unit/test_gone.py::test_a<x>`") == [
        ("test", "tests/unit/test_gone.py::test_a<x>")
    ]
    assert unresolved(text) == [
        "table: gone — no migration, app/db.py or the checkpointer creates table gone",
        "code: x.py — x.py does not exist",
    ]


@pytest.mark.parametrize(
    "span",
    ["`tests: tests/unit/test_x.py::test_a`", "`test:tests/unit/test_x.py::test_a`", "`Code: app/x.py`",
     "`code:`", "`codes: app/x.py`", "`code:  app/x.py`", "`config : config/x.yaml#a`"],
)  # fmt: skip
def test_a_reference_the_check_would_skip_is_malformed(span: str) -> None:
    assert malformed(f"see {span} here") == [span]


def test_a_reference_and_ordinary_inline_code_are_not_malformed() -> None:
    text = "`code: app/x.py` `Note: ordinary` `configuration: x` `x: y` `uv run pytest` `alert: x`"
    assert malformed(text) == []
    assert malformed("`alert:x` `alert: x`", ("alert",)) == ["`alert:x`"]  # the runbooks' own kinds


def write(root: Path, path: str, text: str) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


def test_markers_and_nesting_in_python_tests(tmp_path: Path) -> None:
    write(
        tmp_path,
        "tests/unit/test_x.py",
        "import pytest\n"
        "def test_outer():\n    def test_inner(): ...\n"
        "@pytest.mark.skip(reason='later')\ndef test_skipped(): ...\n"
        "@pytest.mark.skipif(True, reason='never')\ndef test_never(): ...\n"
        "@pytest.mark.skipif(sys.platform == 'win32', reason='posix')\ndef test_posix(): ...\n"
        "@pytest.mark.live\nasync def test_live(): ...\n"
        "class TestGroup:\n    def test_method(self): ...\n"
        "@pytest.mark.live\nclass TestLiveGroup:\n    def test_method(self): ...\n"
        "def helper(): ...\n"
        "@pytest.mark.xfail(run=False, reason='hangs')\ndef test_never_run(): ...\n"
        "@pytest.mark.xfail(reason='known')\ndef test_expected_failure(): ...\n"
        'def test_skips_itself():\n    """Doc."""\n    pytest.skip(\'later\')\n'
        "def test_skips_later():\n    if False:\n        pytest.skip('never')\n",
    )
    write(
        tmp_path,
        "tests/unit/test_gone.py",
        "import pytest\npytest.skip('off', allow_module_level=True)\ndef test_a(): ...\n",
    )
    write(
        tmp_path,
        "tests/unit/test_live_module.py",
        "import pytest\npytestmark = [pytest.mark.live]\ndef test_a(): ...\n",
    )
    write(
        tmp_path,
        "tests/unit/test_annotated_live.py",
        "import pytest\npytestmark: list = [pytest.mark.live]\ndef test_a(): ...\n",
    )
    write(
        tmp_path,
        "tests/unit/test_missing_dep.py",
        "import pytest\nlib = pytest.importorskip('no_such_module_for_doc_refs')\ndef test_a(): ...\n",
    )
    write(
        tmp_path,
        "tests/unit/test_present_dep.py",
        "import pytest\nyaml = pytest.importorskip('yaml')\ndef test_a(): ...\n",
    )

    def why(name: str) -> str | None:
        return resolve("test", name, root=tmp_path)

    assert why("tests/unit/test_x.py::test_outer") is None
    assert why("tests/unit/test_x.py::test_posix") is None  # a conditional skip still runs somewhere
    assert why("tests/unit/test_x.py::TestGroup::test_method") is None
    assert "defines no test" in (why("tests/unit/test_x.py::test_inner") or "")
    assert "defines no test" in (why("tests/unit/test_x.py::helper") or "")
    assert "skipped unconditionally" in (why("tests/unit/test_x.py::test_skipped") or "")
    assert "skipped unconditionally" in (why("tests/unit/test_x.py::test_never") or "")
    assert "live test" in (why("tests/unit/test_x.py::test_live") or "")
    assert "live test" in (why("tests/unit/test_x.py::TestLiveGroup::test_method") or "")
    assert "no test class" in (why("tests/unit/test_x.py::NoGroup::test_method") or "")
    assert "nested too deep" in (why("tests/unit/test_x.py::TestGroup::test_method::x") or "")
    assert "skipped unconditionally" in (why("tests/unit/test_gone.py::test_a") or "")
    assert "live test" in (why("tests/unit/test_live_module.py::test_a") or "")
    assert "live test" in (why("tests/unit/test_annotated_live.py::test_a") or "")
    assert "skipped unconditionally" in (why("tests/unit/test_missing_dep.py::test_a") or "")
    assert why("tests/unit/test_present_dep.py::test_a") is None
    assert "skipped unconditionally" in (why("tests/unit/test_x.py::test_never_run") or "")
    assert why("tests/unit/test_x.py::test_expected_failure") is None  # it runs; a pass fails the suite
    assert "skipped unconditionally" in (why("tests/unit/test_x.py::test_skips_itself") or "")
    assert why("tests/unit/test_x.py::test_skips_later") is None
    assert why("tests/unit/./test_x.py::test_outer") is None


def test_a_typescript_name_must_be_declared_outside_a_comment(tmp_path: Path) -> None:
    write(
        tmp_path,
        "web/src/a.tsx",
        "// AiNote was removed\n/* export function Old() {} */\nexport const safe = 1;\n"
        "export function Shown() { return safe; }\nexport type Props = {};\ninterface Inner {}\n",
    )
    for name in ("safe", "Shown", "Props", "Inner"):
        assert resolve("code", f"web/src/a.tsx::{name}", root=tmp_path) is None, name
    for name in ("AiNote", "Old"):
        assert "never declares" in (resolve("code", f"web/src/a.tsx::{name}", root=tmp_path) or ""), name


def test_skipped_typescript_tests(tmp_path: Path) -> None:
    write(
        tmp_path,
        "web/src/a.test.tsx",
        'describe("A", () => {\n  it.skip("later", () => {});\n  it(\'runs\', () => {});\n'
        "  it.todo(`someday`);\n  test.fixme('broken', () => {});\n});\n",
    )
    assert resolve("test", "web/src/a.test.tsx::runs", root=tmp_path) is None
    assert resolve("test", "web/src/a.test.tsx::A", root=tmp_path) is None
    for title in ("later", "someday", "broken"):
        assert "is skipped" in (resolve("test", f"web/src/a.test.tsx::{title}", root=tmp_path) or "")

    write(
        tmp_path,
        "web/src/b.test.tsx",
        "// it('commented', () => {});\n"
        "/* test('blocked', () => {});\n   it('blocked too', () => {}); */\n"
        "const url = 'http://x/* not a comment */';\n"
        "describe.skip('Off', () => {\n  it('inside off', () => {});\n});\n"
        "describe('On', () => {\n  it('inside on', () => {});\n"
        "  test('self skip', () => {\n    test.skip();\n    expect(1).toBe(1);\n  });\n"
        "  test('late skip', () => {\n    expect(1).toBe(1);\n    test.skip(true, 'never');\n  });\n"
        "  it('regex', () => {\n    expect(/x/.test('not a title')).toBe(false);\n  });\n"
        "});\n",
    )

    def why(title: str) -> str:
        return resolve("test", f"web/src/b.test.tsx::{title}", root=tmp_path) or ""

    for title in ("commented", "blocked", "blocked too", "not a title"):
        assert "has no it/test/describe titled" in why(title), title
    for title in ("Off", "inside off", "self skip"):
        assert "is skipped" in why(title), title
    for title in ("On", "inside on", "late skip", "regex"):
        assert why(title) == "", title


def test_tables_come_from_migrations_the_ledger_and_the_checkpointer(tmp_path: Path) -> None:
    every = tables()
    for table in (
        "documents", "chunks", "skill_taxonomy", "kg_extractions", "kg_entities", "kg_relations",
        "kg_communities", "kg_resolution_cache", "runs", "run_events", "applications", "audit_log", "uploads",
        "legacy_ats_imports", "legacy_ats_statuses", "kb_state", "schema_migrations",
        "checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations",
    ):  # fmt: skip
        assert table in every, table

    write(
        tmp_path,
        "db/migrations/001.sql",
        "-- CREATE TABLE commented_out (x int);\nCREATE TABLE a (x int);\n"
        "create table if not exists public.b (x int);\n",
    )
    write(tmp_path, "db/migrations/002.sql", "DROP TABLE IF EXISTS a;\n")
    write(tmp_path, "app/db.py", '"CREATE TABLE IF NOT EXISTS schema_migrations ("\n')
    found = tables(tmp_path)
    assert "b" in found and "schema_migrations" in found and "checkpoints" in found
    assert "a" not in found and "commented_out" not in found

    write(
        tmp_path, "db/migrations/003.sql", "/* CREATE TABLE in_block (x int); */\nCREATE TABLE a (y int);\n"
    )
    write(tmp_path, "db/migrations/004.sql", "CREATE TABLE c (x int);\nDROP TABLE b, c;\n")
    tables.cache_clear()
    found = tables(tmp_path)
    assert "a" in found, "a table dropped and created again exists"
    assert "b" not in found and "c" not in found and "in_block" not in found


@pytest.mark.parametrize(
    "ddl",
    [
        "ALTER TABLE a RENAME TO b;",
        "alter table if exists a rename to b;",
        "CREATE UNLOGGED TABLE u (x int);",
        "CREATE TEMPORARY TABLE t (x int);",
        'CREATE TABLE "Quoted" (x int);',
        'DROP TABLE IF EXISTS public."Quoted";',
    ],
)
def test_ddl_the_table_list_cannot_follow_fails_loudly(tmp_path: Path, ddl: str) -> None:
    write(tmp_path, "db/migrations/001.sql", f"CREATE TABLE a (x int);\n{ddl}\n")
    write(tmp_path, "app/db.py", "")
    with pytest.raises(ValueError, match="teach _sql_tables"):
        tables(tmp_path)


def test_audit_actions_are_read_from_the_code(tmp_path: Path) -> None:
    actions, unreadable = audit_writes()
    assert not unreadable, f"AuditEntry calls whose action cannot be read: {unreadable}"
    assert {"run.created", "run.decision", "run.deleted", "application.status_changed"} <= set(actions)
    assert actions["run.deleted"] == ("app/retention.py",)

    write(
        tmp_path,
        "app/x.py",
        "AuditEntry(actor='user', action='doc.replaced' if old else 'doc.added', entity='profile')\n"
        "audit.AuditEntry(actor='user', action='doc.deleted', entity='profile')\n"
        "AuditEntry(actor='user', action=computed, entity='profile')\n",
    )
    write(
        tmp_path,
        "mcp_servers/y.py",
        "AuditEntry(actor='agent', action=f'app.{kind}', entity='application')\n",
    )
    actions, unreadable = audit_writes(tmp_path)
    assert set(actions) == {"doc.replaced", "doc.added", "doc.deleted"}
    assert unreadable == ("app/x.py:3", "mcp_servers/y.py:1")


def test_a_result_must_be_committed(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    write(tmp_path, "evals/results/committed.json", "{}")
    write(tmp_path, "evals/results/loose.json", "{}")
    git("add", "evals/results/committed.json")
    assert resolve("result", "evals/results/committed.json", root=tmp_path) is None
    assert "not committed" in (resolve("result", "evals/results/loose.json", root=tmp_path) or "")


# ---- specs/016: commands, routes and directories ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("uv run python scripts/sdlc_metrics.py --since 2026-12-01 --write", None),
        (
            'uv run python scripts/new_spec.py "Feature title" --section 13',
            None,
        ),  # positional arguments are free
        ("uv run python scripts/sdlc_metrics.py --no-such-flag", "declares no option --no-such-flag"),
        ("uv run python scripts/no_such_script.py", "does not exist"),
        ("uv run python -m evals.gate", None),
        ("uv run python -m no_such_module", "no module"),
        ("uv run python -m json.tool", None),  # an installed package's module, found without importing it
        ("uv run python evals/injection_eval.py --mode heuristics", None),
        ("uv run python evals/injection_eval.py --mode=pipeline", None),
        ("uv run python evals/injection_eval.py --mode deterministic", "--mode takes heuristics or pipeline"),
        ("uv run pytest tests/unit/test_sdlc_git.py -q", None),
        ("uv run pytest tests/unit/test_nothing_here.py", "does not exist"),
        ("uv run uvicorn app.main:app_factory --factory --reload", None),
        ("uv run ruff check . && uv run ruff format --check .", None),
        ("make k8s-up", None),
        ("make no-such-target", "has no target no-such-target"),
        ("docker compose up -d", None),
        ("docker compose up -d postgres api", None),
        ("docker compose --profile local up -d ollama", None),
        ("docker compose -f deploy/observability/langfuse.compose.yml up -d", None),
        ("docker compose up -d no-such-service", "has no service no-such-service"),
        ("docker compose --profile no-such-profile up -d", "has no profile no-such-profile"),
        ("cd web && pnpm dev", None),
        ("cd web && pnpm test:e2e", None),
        ("pnpm no-such-script", "has no script no-such-script"),
        ("git log --oneline -5", None),
        ("rm -rf /", "is not a command the reference check knows"),
    ],
    ids=lambda v: v if isinstance(v, str) and len(v) < 40 else None,
)
def test_command_references(value: str, why: str | None) -> None:
    result = resolve("cmd", value)
    assert result is None if why is None else (result is not None and why in result), result


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("GET /metrics/summary", None),
        ("GET /runs/{id}", None),  # a parameter matches the API's {run_id} in the same position
        ("POST /runs/{run_id}/resume", None),
        ("DELETE /runs/{run_id}/events", "has no DELETE /runs/{run_id}/events"),
        ("GET /no/such/route", "has no GET /no/such/route"),
        ("/", None),
        ("/run?id=abc", None),  # a query string is not part of the page
        ("/dashboard", None),
        ("/no-such-page", "no page /no-such-page"),
        ("runs", "a route is [METHOD] /path"),
    ],
)
def test_route_references(value: str, why: str | None) -> None:
    result = resolve("route", value)
    assert result is None if why is None else (result is not None and why in result), result


def test_a_module_reference_runs_no_code(tmp_path: Path) -> None:
    """Resolving ``-m pkg.mod`` must not import ``pkg``: its ``__init__`` is whatever a document points at."""
    marker = tmp_path / "ran"
    write(tmp_path, "pkg/__init__.py", f"open({str(marker)!r}, 'w').close()\n")
    write(tmp_path, "pkg/mod.py", "")
    assert resolve("cmd", "uv run python -m pkg.mod", root=tmp_path) is None
    assert "no module" in (resolve("cmd", "uv run python -m pkg.missing", root=tmp_path) or "")
    assert not marker.exists()


def test_dir_references() -> None:
    assert resolve("dir", "agentkit/sdlc") is None
    assert resolve("dir", ".claude/skills") is None
    assert resolve("dir", "README.md") == "README.md is not a directory"
    assert resolve("dir", "../outside") == "../outside is not a path inside the repository"
