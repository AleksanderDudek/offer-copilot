"""``agentkit.sdlc.pull_requests`` (specs/016 AC4): merged pull requests from GitHub's GraphQL search, paged until
the search is exhausted — lead time, the share an AI reviewer looked at, and its threads addressed or left open. Any
failure makes the section unavailable with a reason that never holds the token."""

from __future__ import annotations

import json
import logging
from datetime import date
from typing import Any

import httpx
import pytest
import respx

from agentkit.sdlc.github import GRAPHQL_URL, PrSummary, Unavailable, percentile, pull_requests

TOKEN = "ghp_secret-token-value"
SINCE, UNTIL = date(2026, 12, 1), date(2026, 12, 9)
AI = (
    "claude[bot]",
    "github-actions",
)  # the command's default is ("claude",); [bot] is stripped on both sides


def pr(
    number: int,
    first_commit: str,
    merged: str,
    reviewers: tuple[str, ...] = (),
    commenters: tuple[str, ...] = (),
    threads: tuple[tuple[str, bool, bool], ...] = (),
    more: int = 0,
) -> dict[str, Any]:
    """``threads``: (first comment's author, isResolved, isOutdated); ``more``: reviews beyond those returned."""
    return {
        "number": number,
        "mergedAt": merged,
        "commits": {"nodes": [{"commit": {"committedDate": first_commit}}]},
        "reviews": {
            "totalCount": len(reviewers) + more,
            "nodes": [{"author": {"login": a}} for a in reviewers],
        },
        "comments": {"totalCount": len(commenters), "nodes": [{"author": {"login": a}} for a in commenters]},
        "reviewThreads": {
            "totalCount": len(threads),
            "nodes": [
                {"isResolved": r, "isOutdated": o, "comments": {"nodes": [{"author": {"login": a}}]}}
                for a, r, o in threads
            ],
        },
    }


def page(nodes: list[dict[str, Any]], cursor: str | None = None, total: int | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "data": {
                "search": {
                    "issueCount": len(nodes) if total is None else total,
                    "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
                    "nodes": nodes,
                }
            }
        },
    )


async def run() -> PrSummary | Unavailable:
    async with httpx.AsyncClient() as client:
        return await pull_requests("acme/copilot", TOKEN, SINCE, UNTIL, AI, client)


@respx.mock
async def test_pull_requests_are_paged_until_the_search_is_exhausted() -> None:
    route = respx.post(GRAPHQL_URL).mock(
        side_effect=[
            page([pr(1, "2026-12-01T10:00:00Z", "2026-12-01T12:00:00Z")], cursor="c1", total=2),
            page([pr(2, "2026-12-02T10:00:00Z", "2026-12-03T10:00:00Z")], total=2),
        ]
    )
    summary = await run()
    assert isinstance(summary, PrSummary) and summary.merged == 2
    assert (summary.not_read, summary.truncated) == (0, 0)
    first, second = (json.loads(call.request.content) for call in route.calls)
    assert first["variables"]["q"] == (
        "repo:acme/copilot is:pr is:merged merged:2026-12-01T00:00:00+00:00..2026-12-09T23:59:59+00:00"
    )
    assert first["variables"]["first"] == 50
    assert first["variables"]["cursor"] is None and second["variables"]["cursor"] == "c1"
    assert route.calls[0].request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert (summary.lead_time_p50_h, summary.lead_time_p90_h) == (13.0, 21.8)  # 2 h and 24 h


@respx.mock
async def test_ai_review_share_and_thread_outcomes() -> None:
    respx.post(GRAPHQL_URL).mock(
        return_value=page(
            [
                pr(
                    1,
                    "2026-12-01T10:00:00Z",
                    "2026-12-01T12:00:00Z",
                    reviewers=("claude",),  # GraphQL names a bot without "[bot]"
                    threads=(("claude", True, False), ("claude", False, True), ("claude", False, False)),
                ),
                pr(2, "2026-12-02T10:00:00Z", "2026-12-02T11:00:00Z", commenters=("GitHub-Actions[bot]",)),
                pr(
                    3,
                    "2026-12-02T10:00:00Z",
                    "2026-12-02T11:00:00Z",
                    reviewers=("alice",),
                    threads=(("alice", False, False),),  # a person's thread is not the AI's
                ),
                pr(4, "2026-12-03T10:00:00Z", "2026-12-03T11:00:00Z"),
            ]
        )
    )
    summary = await run()
    assert isinstance(summary, PrSummary)
    assert (summary.merged, summary.ai_reviewed, summary.ai_review_share) == (4, 2, 0.5)
    assert (summary.ai_threads, summary.ai_threads_addressed, summary.ai_threads_open) == (3, 2, 1)


@respx.mock
async def test_merges_outside_the_window_are_dropped() -> None:
    respx.post(GRAPHQL_URL).mock(
        return_value=page(
            [
                pr(1, "2026-11-30T10:00:00Z", "2026-11-30T23:59:59Z"),  # the day before, in UTC
                pr(2, "2026-12-09T10:00:00Z", "2026-12-09T23:59:59Z"),  # the last second of the window
                pr(3, "2026-12-09T10:00:00Z", "2026-12-10T00:00:00Z"),  # the window has ended
            ]
        )
    )
    summary = await run()
    assert isinstance(summary, PrSummary) and summary.merged == 1


@respx.mock
async def test_search_cap_and_truncated_pull_requests_are_reported() -> None:
    respx.post(GRAPHQL_URL).mock(
        return_value=page(
            [
                pr(1, "2026-12-01T10:00:00Z", "2026-12-01T12:00:00Z", reviewers=("alice",), more=60),
                pr(2, "2026-12-01T10:00:00Z", "2026-12-01T12:00:00Z"),
            ],
            total=1234,  # the search found more than it returns
        )
    )
    summary = await run()
    assert isinstance(summary, PrSummary)
    assert (summary.merged, summary.not_read, summary.truncated) == (2, 1232, 1)


def test_percentiles_interpolate() -> None:
    assert percentile([], 0.5) is None and percentile([5.0], 0.9) == 5.0
    assert (percentile([1.0, 2.0, 3.0, 4.0], 0.5), percentile([1.0, 2.0, 3.0, 4.0], 0.9)) == (2.5, 3.7)


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (httpx.Response(401, json={"message": f"Bad credentials {TOKEN}"}), "GitHub answered HTTP 401"),
        (httpx.Response(403, json={"message": "Resource not accessible"}), "GitHub answered HTTP 403"),
        (httpx.Response(502, text=f"<html>{TOKEN}</html>"), "GitHub answered HTTP 502"),
        (
            httpx.Response(200, json={"errors": [{"type": "RATE_LIMITED", "message": f"limit for {TOKEN}"}]}),
            "GitHub rate limit reached",
        ),
        (
            httpx.Response(200, json={"data": None, "errors": [{"type": "NOT_FOUND", "message": TOKEN}]}),
            "GitHub query failed (NOT_FOUND)",
        ),
        (httpx.Response(200, text="not json"), "GitHub answered with no data"),
        (httpx.ConnectError("connection refused"), "GitHub unreachable (ConnectError)"),
        # an error type is echoed only in GitHub's own form: never text that would break the report's table
        (
            httpx.Response(200, json={"errors": [{"type": "Bad | type\n## injected"}]}),
            "GitHub query failed (error)",
        ),
        # a body of another shape: unavailable, not a traceback
        (httpx.Response(200, json={"errors": {"type": "X"}}), "GitHub query failed (error)"),
        (httpx.Response(200, json={"errors": ["boom"]}), "GitHub query failed (error)"),
        (httpx.Response(200, json={"data": {"search": {"nodes": None}}}), "GitHub gave an unexpected answer"),
        (
            httpx.Response(
                200,
                json={
                    "data": {
                        "search": {
                            "issueCount": 1,
                            "pageInfo": {"hasNextPage": False},
                            "nodes": [{"mergedAt": "2026-12-02T10:00:00Z", "commits": None}],
                        }
                    }
                },
            ),
            "GitHub gave an unexpected answer",
        ),
    ],
    ids=[
        "401",
        "403",
        "502",
        "rate-limit",
        "graphql-error",
        "no-json",
        "network",
        "odd-type",
        "errors-object",
        "errors-strings",
        "nodes-null",
        "node-shape",
    ],
)
@respx.mock
async def test_errors_make_the_section_unavailable_without_the_token(
    response: httpx.Response | Exception, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    respx.post(GRAPHQL_URL).mock(side_effect=[response])
    with caplog.at_level(logging.DEBUG):
        result = await run()
    assert result == Unavailable(reason)
    assert TOKEN not in repr(result) and TOKEN not in caplog.text


@respx.mock
async def test_no_token_means_no_request() -> None:
    route = respx.post(GRAPHQL_URL)
    async with httpx.AsyncClient() as client:
        result = await pull_requests("acme/copilot", None, SINCE, UNTIL, AI, client)
    assert result == Unavailable("GITHUB_TOKEN is not set") and not route.called


@pytest.mark.parametrize(
    ("slug", "token", "reason"),
    [
        ("acme/copilot", "ghp_\u2019quote", "GITHUB_TOKEN is malformed"),  # never encoded into a header
        ("acme/copilot", "ghp_two\nlines", "GITHUB_TOKEN is malformed"),
        ("acme/copilot is:public org:other", TOKEN, "not an owner/repo slug"),  # no qualifiers in the search
        ("acme/co|pilot", TOKEN, "not an owner/repo slug"),
    ],
    ids=["non-ascii", "newline", "qualifiers", "pipe"],
)
@respx.mock
async def test_a_bad_token_or_slug_sends_nothing(slug: str, token: str, reason: str) -> None:
    route = respx.post(GRAPHQL_URL)
    async with httpx.AsyncClient() as client:
        result = await pull_requests(slug, token, SINCE, UNTIL, AI, client)
    assert result == Unavailable(reason)
    assert not route.called
