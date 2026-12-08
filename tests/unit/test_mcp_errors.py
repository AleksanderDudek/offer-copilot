"""A tool's own refusal reaches the client as it is; a crash reaches it without its text, which may name a database
host, a user or a path (OWASP LLM02/LLM07: the client passes tool errors on to a model)."""

from __future__ import annotations

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from mcp_servers.common import logged

SECRET = "connection to db.internal:5432 failed for user copilot"


@logged("test")
async def crashes() -> None:
    raise RuntimeError(SECRET)


@logged("test")
def crashes_sync() -> None:
    raise OSError(SECRET)


@logged("test")
async def refuses() -> None:
    raise ToolError("no document 'cv-2'")


async def test_a_crash_is_masked_and_a_refusal_is_not(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(ToolError) as crash:
        await crashes()
    assert SECRET not in str(crash.value) and "crashes failed inside the test server" in str(crash.value)
    assert isinstance(crash.value.__cause__, RuntimeError)  # the server keeps the cause for its log
    with pytest.raises(ToolError) as sync_crash:
        crashes_sync()
    assert SECRET not in str(sync_crash.value)
    with pytest.raises(ToolError, match="no document 'cv-2'"):
        await refuses()
    assert any(SECRET in str(getattr(r, "error", "")) for r in caplog.records)  # the detail is logged


def test_the_process_log_names_tool_arguments_without_their_text(caplog: pytest.LogCaptureFixture) -> None:
    """The run's event log keeps a 120-character summary of each argument; the process log, kept outside the system,
    only their sizes: a research query or an offer's title is someone's text (docs/governance/data-retention.md)."""
    import logging
    import time

    from agentkit.mcp.gateway import MCPToolGateway

    gateway = MCPToolGateway.__new__(MCPToolGateway)
    with caplog.at_level(logging.INFO, logger="agentkit.mcp.gateway"):
        gateway._report(
            "tracker",
            "save_application",
            {"title": "Senior AI Engineer at ACME", "k": 3},
            time.monotonic(),
            None,
        )
    (record,) = [r for r in caplog.records if r.getMessage() == "tool call"]
    assert record.x_args == {"title": "<26 chars>", "k": 3}  # type: ignore[attr-defined]
    assert "ACME" not in str(record.__dict__)
