"""specs/013: the reference resolver behind the governance documents and the runbooks. A good reference of each kind
holds; a renamed, nested, live, skipped, self-citing or missing one fails with a sentence saying why."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.doc_refs import audit_writes, refs, resolve, tables, unresolved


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
        ("config", "config/guardrails.yaml#input.max_offer_chars"),
        ("setting", "RETENTION_DAYS"),
        ("setting", "ANTHROPIC_API_KEY"),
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
        ("test", "tests/unit/test_nowhere.py::test_x", "does not exist"),
        ("test", "tests/unit/test_runbooks.py", "<file>::<test>"),
        ("test", "web/src/components/Markdown.test.tsx::drops raw HTML", "no it/test/describe titled"),
        ("test", "web/src/components/Markdown.tsx::Markdown", "not a Vitest or Playwright test file"),
        ("code", "app/graph/nodes/common.py::Pseudonymizer", "only imported"),  # imported, defined elsewhere
        ("code", "app/services/runs.py::RunManager.no_such_method", "has no RunManager.no_such_method"),
        ("code", "app/services/runs.py::no_such_function", "does not define"),
        ("code", "web/src/components/Markdown.tsx::NoSuchComponent", "never names"),
        ("code", "../outside.py", "not a path inside the repository"),
        ("code", "/etc/hosts", "not a path inside the repository"),
        ("config", "config/guardrails.yaml#input.no_such_key", "has no key"),
        ("config", "config/guardrails.yaml", "<file>#<dotted.key>"),
        ("setting", "NO_SUCH_SETTING", "not a setting"),
        ("table", "no_such_table", "creates table"),
        ("result", "evals/results/private/mine.json", "private result"),
        ("result", "evals/results/no-such-result.json", "does not exist"),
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
    assert unresolved(text) == [
        "table: gone — no migration, app/db.py or the checkpointer creates table gone",
        "code: x.py — x.py does not exist",
    ]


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
        "def helper(): ...\n",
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
