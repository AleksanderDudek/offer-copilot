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
