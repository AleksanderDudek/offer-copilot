"""The Playwright server drops a database at every start and runs on a developer's shell: it refuses anything but a
local throw-away database and drops exported provider keys and tracing settings (specs/011 review)."""

from __future__ import annotations

import os

import pytest

from scripts.e2e_server import PINNED, check_database, clean_environment, connected_locally


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5433/copilot",
        "postgresql://u:p@localhost:5433/e2e_but_not_last",
        "postgresql://u:p@localhost:5433/copilot_e2e_backup",
    ],
)
def test_only_a_database_named_for_the_tests_is_dropped(url: str) -> None:
    with pytest.raises(SystemExit, match="_e2e"):
        check_database(url)


def test_a_remote_database_needs_force() -> None:
    url = "postgresql://u:p@db.example.com:5432/copilot_e2e"
    with pytest.raises(SystemExit, match="--force"):
        check_database(url)
    assert check_database(url, force=True) == "copilot_e2e"
    assert check_database("postgresql://u:p@127.0.0.1:5433/copilot_e2e") == "copilot_e2e"


def test_outbound_settings_are_dropped_and_named(monkeypatch: pytest.MonkeyPatch) -> None:
    outbound = {
        "ANTHROPIC_API_KEY": "x",
        "LANGFUSE_SECRET_KEY": "x",
        "LANGFUSE_HOST": "x",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "x",
        "AZURE_OPENAI_ENDPOINT": "x",
        "REDIS_URL": "x",
        "MODEL_PROFILE": "x",
        "MODEL__WRITER": "x",
        "ADMIN_TOKEN": "x",
        "PGHOST": "x",
        "PGHOSTADDR": "x",
        "PGSERVICE": "x",
        "PGSERVICEFILE": "x",
    }
    kept = {"E2E_DATABASE_URL": "postgresql://localhost/copilot_e2e", "PATH": "/bin", "CI": "1"}
    environ = {**outbound, **kept}
    monkeypatch.setattr(os, "environ", environ)  # a copy: the test process keeps its own variables
    dropped = clean_environment()
    assert set(outbound) <= set(dropped)
    # what the project's .env could bring back is pinned: an exported variable wins over .env
    assert environ == {**kept, **PINNED}
    assert PINNED == {"REDIS_URL": "", "CACHE_BACKEND": "memory", "MODEL_PROFILE": ""}


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5433/copilot_e2e?hostaddr=10.1.2.3",
        "postgresql://u:p@localhost/copilot_e2e?service=prod",
        "host=localhost hostaddr=10.1.2.3 dbname=copilot_e2e",
    ],
)
def test_a_url_that_sends_the_connection_elsewhere_needs_force(url: str) -> None:
    with pytest.raises(SystemExit, match="--force"):
        check_database(url)
    assert check_database(url, force=True) == "copilot_e2e"


@pytest.mark.parametrize(
    ("host", "hostaddr", "local"),
    [
        ("/tmp", "", True),  # a Unix socket
        ("localhost", "127.0.0.1", True),
        ("localhost", "::1", True),
        ("localhost", "10.1.2.3", False),  # a name that resolved elsewhere
        ("db.example.com", "203.0.113.5", False),
        ("db.example.com", "", False),
    ],
)
def test_the_server_reached_must_be_this_machine(host: str, hostaddr: str, local: bool) -> None:
    assert connected_locally(host, hostaddr) is local
