"""specs/014 AC7: the index hook's client starts the re-index through the API and waits for its outcome."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest

from scripts import k8s_index

TOKEN = "admin-t0ken-never-printed"
Reply = dict[str, Any] | Exception | int


class FakeAPI:
    """Answers POST and GET on /admin/rebuild-index from two scripts; records what it was sent."""

    def __init__(self, posts: list[Reply], gets: list[Reply]) -> None:
        self.posts: Iterator[Reply] = iter(posts)
        self.gets: Iterator[Reply] = iter(gets)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.path == "/admin/rebuild-index"
        reply = next(self.posts if request.method == "POST" else self.gets)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return httpx.Response(reply, json={"detail": "no"})
        body = (
            {"progress": reply, "status_url": "/admin/rebuild-index"} if request.method == "POST" else reply
        )
        return httpx.Response(202 if request.method == "POST" else 200, json=body)

    @property
    def methods(self) -> list[str]:
        return [r.method for r in self.requests]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


RUNNING = {"status": "running", "stage": "ingest", "pending": False}
DONE = {
    "status": "done",
    "stage": None,
    "pending": False,
    "ingest": {"documents": 3},
    "graph": {"entities": 9},
}


def run(api: FakeAPI, timeout: float = 60, extractor: str = "rules") -> tuple[int, Clock]:
    clock = Clock()
    env = {
        "API_URL": "http://oc-offer-copilot-api:8000",
        "ADMIN_TOKEN": TOKEN,
        "INDEX_EXTRACTOR": extractor,
        "INDEX_TIMEOUT_S": str(timeout),
    }
    code = k8s_index.main(env, transport=httpx.MockTransport(api), clock=clock, sleep=clock.sleep)
    return code, clock


@pytest.fixture
def output(capsys: pytest.CaptureFixture[str]) -> Callable[[], str]:
    def read() -> str:
        out = capsys.readouterr()
        text = out.out + out.err
        assert TOKEN not in text
        return text

    return read


def test_done_exits_0_and_sends_the_extractor_and_the_token(output: Callable[[], str]) -> None:
    api = FakeAPI(posts=[RUNNING], gets=[RUNNING, {**RUNNING, "stage": "graph"}, DONE])
    code, _ = run(api, extractor="rules")
    assert code == 0
    assert api.methods == ["POST", "GET", "GET", "GET"]
    assert api.requests[0].url.params["extractor"] == "rules"
    assert {r.headers["authorization"] for r in api.requests} == {f"Bearer {TOKEN}"}
    assert "done" in output()


def test_a_failed_re_index_exits_1_with_its_reason(output: Callable[[], str]) -> None:
    api = FakeAPI(posts=[RUNNING], gets=[{"status": "error", "error": "OperationalError: database is down"}])
    assert run(api)[0] == 1
    assert "database is down" in output()


def test_the_deadline_exits_1(output: Callable[[], str]) -> None:
    api = FakeAPI(posts=[RUNNING], gets=[RUNNING] * 1000)
    code, clock = run(api, timeout=30)
    assert code == 1 and 30 <= clock.now < 40
    assert "deadline" in output()


def test_a_refused_connection_is_retried(output: Callable[[], str]) -> None:
    refused = httpx.ConnectError("connection refused")
    api = FakeAPI(posts=[refused, httpx.ReadError("reset"), RUNNING], gets=[refused, DONE])
    assert run(api)[0] == 0
    assert api.methods == ["POST", "POST", "POST", "GET", "GET"]
    output()


def test_a_server_error_is_retried_but_a_refused_token_is_not(output: Callable[[], str]) -> None:
    assert run(FakeAPI(posts=[503, RUNNING], gets=[DONE]))[0] == 0
    api = FakeAPI(posts=[401], gets=[])
    assert run(api)[0] == 1
    assert api.methods == ["POST"]
    assert "401" in output()


def test_an_api_restart_starts_the_re_index_again(output: Callable[[], str]) -> None:
    """The rebuild's progress lives in the API process: after a restart it reports idle, and nothing runs."""
    api = FakeAPI(posts=[RUNNING, RUNNING], gets=[RUNNING, {"status": "idle"}, DONE])
    assert run(api)[0] == 0
    assert api.methods == ["POST", "GET", "GET", "POST", "GET"]
    assert "again" in output()


def test_it_gives_up_after_a_few_restarts(output: Callable[[], str]) -> None:
    starts = k8s_index.MAX_STARTS
    api = FakeAPI(posts=[RUNNING] * starts, gets=[{"status": "idle"}] * starts)
    assert run(api, timeout=600)[0] == 1
    assert api.methods.count("POST") == starts
    output()


def test_a_pass_with_another_one_pending_is_not_done_yet(output: Callable[[], str]) -> None:
    api = FakeAPI(posts=[{**RUNNING, "pending": True}], gets=[{**DONE, "pending": True}, DONE])
    assert run(api)[0] == 0
    assert api.methods == ["POST", "GET", "GET"]
    output()


def test_a_failed_pass_with_another_one_pending_is_not_the_end(output: Callable[[], str]) -> None:
    # the API runs the pending pass next (app/services/profile.py): its result is the one that counts
    failed = {"status": "error", "error": "OperationalError: database is down", "pending": True}
    api = FakeAPI(posts=[{**RUNNING, "pending": True}], gets=[failed, RUNNING, DONE])
    assert run(api)[0] == 0
    assert api.methods == ["POST", "GET", "GET", "GET"]
    assert "re-index done" in output()


@pytest.mark.parametrize("missing", ["API_URL", "ADMIN_TOKEN"])
def test_missing_settings_exit_1_without_a_request(missing: str, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"API_URL": "http://api:8000", "ADMIN_TOKEN": TOKEN}
    del env[missing]
    api = FakeAPI(posts=[], gets=[])
    assert k8s_index.main(env, transport=httpx.MockTransport(api)) == 1
    assert not api.requests
    assert missing in capsys.readouterr().err


def test_an_unknown_extractor_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    env = {"API_URL": "http://api:8000", "ADMIN_TOKEN": TOKEN, "INDEX_EXTRACTOR": "gpt"}
    assert k8s_index.main(env, transport=httpx.MockTransport(FakeAPI([], []))) == 1
    assert "INDEX_EXTRACTOR" in capsys.readouterr().err
