"""Re-index the profile through the API and wait for the outcome: the Helm chart's post-install/post-upgrade hook.

The API owns the profile files and the index (specs/014), so the hook asks it rather than touching either:
``POST /admin/rebuild-index?extractor=…`` with the admin token, then ``GET`` on the same path until the pass is
done or failed. The rebuild's progress lives in the API process: a restart in the middle answers ``idle``, and
then the re-index is started again (at most ``MAX_STARTS`` times).

Environment: ``API_URL`` (e.g. ``http://<release>-api:8000``), ``ADMIN_TOKEN``, ``INDEX_EXTRACTOR``
(``rules`` by default: no model calls; ``auto`` or ``llm`` spend tokens), ``INDEX_TIMEOUT_S`` (900),
``INDEX_POLL_S`` (2). Exit 0 when the re-index is done, 1 when it failed, was refused or ran out of time.
The token goes into the ``Authorization`` header only; nothing printed contains it.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

PATH = "/admin/rebuild-index"
EXTRACTORS = ("rules", "auto", "llm")
MAX_STARTS = 3
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


def say(message: str) -> None:
    print(f"k8s_index: {message}", flush=True)


def fail(message: str) -> int:
    print(f"k8s_index: {message}", file=sys.stderr, flush=True)
    return 1


def wait_for_index(
    client: httpx.Client,
    extractor: str,
    deadline: float,
    poll_s: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> int:
    starts, started = 0, False
    while clock() < deadline:
        try:
            if not started:
                if starts >= MAX_STARTS:
                    return fail(f"the API lost the re-index {MAX_STARTS} times (restarts); giving up")
                resp = client.post(PATH, params={"extractor": extractor})
            else:
                resp = client.get(PATH)
        except httpx.TransportError as exc:  # refused, reset, timed out: the API is starting or restarting
            say(f"API not reachable ({type(exc).__name__}); retrying")
            sleep(poll_s)
            continue
        if resp.status_code in RETRY_STATUSES:
            say(f"API answered HTTP {resp.status_code}; retrying")
            sleep(poll_s)
            continue
        if resp.status_code >= 400:
            return fail(f"API refused the request: HTTP {resp.status_code} (check ADMIN_TOKEN and API_URL)")
        body: dict[str, Any] = resp.json()
        if not started:
            starts, started = starts + 1, True
            say(f"re-index started (extractor {extractor}, attempt {starts})")
            progress = body.get("progress", {})
        else:
            progress = body
        status = progress.get("status")
        if status == "done" and not progress.get("pending"):
            say(f"re-index done: ingest {progress.get('ingest')}, graph {progress.get('graph')}")
            return 0
        if status == "error" and progress.get("pending"):  # the API runs the pending pass next
            say(f"a pass failed; the pending one runs next ({str(progress.get('error', ''))[:200]})")
        elif status == "error":
            return fail(f"re-index failed: {str(progress.get('error', 'no reason given'))[:300]}")
        if status == "idle":  # the API restarted and the pass went with it
            say("the API restarted and lost the re-index; starting it again")
            started = False
            continue
        sleep(poll_s)
    return fail("deadline passed before the re-index finished (INDEX_TIMEOUT_S)")


def main(
    env: Mapping[str, str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    env = os.environ if env is None else env
    api_url, token = env.get("API_URL", ""), env.get("ADMIN_TOKEN", "")
    if not api_url:
        return fail("API_URL is not set")
    if not token:
        return fail("ADMIN_TOKEN is not set")
    extractor = env.get("INDEX_EXTRACTOR", "rules")
    if extractor not in EXTRACTORS:
        return fail(f"INDEX_EXTRACTOR must be one of {', '.join(EXTRACTORS)}")
    timeout_s = float(env.get("INDEX_TIMEOUT_S", "900"))
    poll_s = float(env.get("INDEX_POLL_S", "2"))
    with httpx.Client(
        base_url=api_url, headers={"Authorization": f"Bearer {token}"}, timeout=10.0, transport=transport
    ) as client:
        return wait_for_index(client, extractor, clock() + timeout_s, poll_s, clock, sleep)


if __name__ == "__main__":
    raise SystemExit(main())
