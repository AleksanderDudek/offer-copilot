"""Merged pull requests from GitHub (optional): lead time, how many an AI reviewer looked at, and what became of its
review threads. One GraphQL search per page: review-thread resolution exists only in GraphQL.

Nothing from a response body or the token reaches the result or the logs: a failure is reported by its HTTP status,
an exception's type or one of GitHub's documented error types (``RATE_LIMITED``, ``NOT_FOUND``), and a body of any
other shape is "an unexpected answer"."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import httpx

GRAPHQL_URL = "https://api.github.com/graphql"
PAGE_SIZE = 50
MAX_PAGES = 20  # the search API returns at most 1000 results anyway
SLUG = re.compile(r"[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}")
_ERROR_TYPE = re.compile(r"[A-Z_]{1,40}")  # GitHub's own error types; anything else is not echoed
_SHAPE_ERRORS = (KeyError, TypeError, AttributeError, ValueError, IndexError)

_QUERY = """
query($q: String!, $cursor: String, $first: Int!) {
  search(query: $q, type: ISSUE, first: $first, after: $cursor) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number
        mergedAt
        commits(first: 1) { nodes { commit { committedDate } } }
        reviews(first: 50) { totalCount nodes { author { login } } }
        comments(first: 50) { totalCount nodes { author { login } } }
        reviewThreads(first: 100) {
          totalCount
          nodes { isResolved isOutdated comments(first: 1) { nodes { author { login } } } }
        }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Unavailable:
    reason: str


@dataclass(frozen=True)
class PrSummary:
    merged: int
    lead_time_p50_h: float | None  # first commit to merge
    lead_time_p90_h: float | None
    ai_reviewed: int  # pull requests with a review, comment or thread by an AI reviewer
    ai_threads: int
    ai_threads_addressed: int  # resolved, or outdated (the code under it changed)
    ai_threads_open: int
    not_read: int = 0  # pull requests the search found but did not return (it stops at 1000)
    truncated: int = 0  # pull requests with more reviews, comments or threads than one request reads

    @property
    def ai_review_share(self) -> float | None:
        return round(self.ai_reviewed / self.merged, 4) if self.merged else None


def percentile(values: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (numpy's default)."""
    if not values:
        return None
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (pos - low), 1)


def _login(node: dict[str, Any] | None) -> str:
    """GraphQL names a bot ``claude``, REST ``claude[bot]``: compare without the suffix."""
    login = str(((node or {}).get("author") or {}).get("login") or "")
    return login.removesuffix("[bot]").lower()


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _cut_short(pr: dict[str, Any]) -> bool:
    return any(
        (pr[key].get("totalCount") or 0) > len(pr[key]["nodes"])
        for key in ("reviews", "comments", "reviewThreads")
    )


async def pull_requests(
    slug: str,
    token: str | None,
    since: date,
    until: date,
    ai_logins: tuple[str, ...],
    client: httpx.AsyncClient,
) -> PrSummary | Unavailable:
    """Pull requests of ``slug`` (``owner/repo``) merged from ``since`` 00:00 UTC to the end of ``until`` (UTC).
    ``ai_logins`` are compared without a ``[bot]`` suffix and case-insensitively."""
    token = (token or "").strip()
    if not token:
        return Unavailable("GITHUB_TOKEN is not set")
    if not (token.isascii() and token.isprintable()):
        return Unavailable(
            "GITHUB_TOKEN is malformed"
        )  # never quoted: an encoding error would show part of it
    if not SLUG.fullmatch(slug):
        return Unavailable("not an owner/repo slug")  # anything else would add qualifiers to the search
    bots = {login.removesuffix("[bot]").lower() for login in ai_logins}
    start = datetime(since.year, since.month, since.day, tzinfo=UTC)
    end = datetime(until.year, until.month, until.day, 23, 59, 59, tzinfo=UTC)
    query = f"repo:{slug} is:pr is:merged merged:{start.isoformat()}..{end.isoformat()}"
    nodes: list[dict[str, Any]] = []
    found = fetched = 0
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        try:
            resp = await client.post(
                GRAPHQL_URL,
                json={"query": _QUERY, "variables": {"q": query, "cursor": cursor, "first": PAGE_SIZE}},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                timeout=30.0,
            )
        except httpx.HTTPError as exc:
            return Unavailable(f"GitHub unreachable ({type(exc).__name__})")
        if resp.status_code != 200:
            return Unavailable(f"GitHub answered HTTP {resp.status_code}")
        try:
            body = resp.json()
        except ValueError:
            return Unavailable("GitHub answered with no data")
        try:
            errors = (body.get("errors") or []) if isinstance(body, dict) else []
            types = [e.get("type") if isinstance(e, dict) else None for e in errors]
            if "RATE_LIMITED" in types:
                return Unavailable("GitHub rate limit reached")
            if errors:
                kind = types[0] if isinstance(types[0], str) and _ERROR_TYPE.fullmatch(types[0]) else "error"
                return Unavailable(f"GitHub query failed ({kind})")
            search = ((body.get("data") or {}) if isinstance(body, dict) else {}).get("search")
            if not search:
                return Unavailable("GitHub answered with no data")
            page = [n for n in search["nodes"] if isinstance(n, dict)]
            found = int(search.get("issueCount") or 0)
            fetched += len(page)
            # the search reads dates its own way: the window is applied again on mergedAt
            nodes.extend(n for n in page if n.get("mergedAt") and start <= _when(n["mergedAt"]) <= end)
            if not search["pageInfo"]["hasNextPage"]:
                break
            cursor = search["pageInfo"]["endCursor"]
        except _SHAPE_ERRORS:
            return Unavailable("GitHub gave an unexpected answer")
    try:
        return _summary(nodes, found, fetched, bots)
    except _SHAPE_ERRORS:
        return Unavailable("GitHub gave an unexpected answer")


def _summary(nodes: list[dict[str, Any]], found: int, fetched: int, bots: set[str]) -> PrSummary:

    lead_times: list[float] = []
    reviewed = threads = addressed = 0
    for n in nodes:
        first = n["commits"]["nodes"]
        if first:
            delta = _when(n["mergedAt"]) - _when(first[0]["commit"]["committedDate"])
            lead_times.append(delta.total_seconds() / 3600)
        people = {_login(r) for r in n["reviews"]["nodes"]} | {_login(c) for c in n["comments"]["nodes"]}
        ai_threads = [
            t for t in n["reviewThreads"]["nodes"] if _login(next(iter(t["comments"]["nodes"]), None)) in bots
        ]
        reviewed += bool(people & bots or ai_threads)
        threads += len(ai_threads)
        addressed += sum(1 for t in ai_threads if t["isResolved"] or t["isOutdated"])
    return PrSummary(
        not_read=max(0, found - fetched),
        truncated=sum(1 for n in nodes if _cut_short(n)),
        merged=len(nodes),
        lead_time_p50_h=percentile(lead_times, 0.5),
        lead_time_p90_h=percentile(lead_times, 0.9),
        ai_reviewed=reviewed,
        ai_threads=threads,
        ai_threads_addressed=addressed,
        ai_threads_open=threads - addressed,
    )
