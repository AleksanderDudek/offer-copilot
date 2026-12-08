"""API authentication (keys, local mode), rate limiting and upload checks — without a server or database."""

from __future__ import annotations

import io
import ipaddress
import zipfile
from typing import Any

import pytest
from starlette.requests import HTTPConnection, Request

from app.api.auth import (
    ApiKeyAuthenticator,
    AuthError,
    LocalAuthenticator,
    host_name,
    parse_api_keys,
    presented_key,
)
from app.api.ratelimit import MemoryLimiter, RedisLimiter
from app.services.errors import InvalidInputError, PayloadTooLargeError, UnsupportedMediaError
from app.services.uploads import check_file, safe_filename

KEY = "k3y-for-tests-0123456789"


def request(
    headers: dict[str, str] | None = None,
    client: str = "127.0.0.1",
    host: str = "localhost:8000",
    method: str = "GET",
) -> Request:
    raw = [(b"host", host.encode())] + [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return Request(
        {"type": "http", "method": method, "path": "/runs", "headers": raw, "client": (client, 5000)}
    )


# -- API keys ----------------------------------------------------------------------------------------


def test_parse_api_keys() -> None:
    assert parse_api_keys(f"ci:{KEY}, {KEY}x") == {"ci": KEY, "default": KEY + "x"}
    assert parse_api_keys("") == {}
    with pytest.raises(ValueError, match="shorter than 16"):
        parse_api_keys("ci:short")
    with pytest.raises(ValueError, match="twice"):
        parse_api_keys(f"a:{KEY},a:{KEY}y")


@pytest.mark.parametrize(
    ("headers", "principal"),
    [
        ({"Authorization": f"Bearer {KEY}"}, "key:ci"),
        ({"authorization": f"bearer {KEY}"}, "key:ci"),
        ({"X-API-Key": KEY}, "key:ci"),
    ],
)
def test_api_key_accepted(headers: dict[str, str], principal: str) -> None:
    auth = ApiKeyAuthenticator({"ci": KEY, "ui": KEY + "-ui"})
    assert auth.authenticate(request(headers, client="203.0.113.9", host="copilot.example")).id == principal


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"X-API-Key": KEY[:-1]}])
def test_api_key_refused(headers: dict[str, str]) -> None:
    with pytest.raises(AuthError) as exc_info:
        ApiKeyAuthenticator({"ci": KEY}).authenticate(request(headers))
    assert exc_info.value.status == 401 and "WWW-Authenticate" in exc_info.value.headers
    assert KEY not in exc_info.value.message


# -- local mode --------------------------------------------------------------------------------------

LOCAL = LocalAuthenticator(
    [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")], {"localhost", "127.0.0.1", "::1"}
)


@pytest.mark.parametrize(("client", "host"), [("127.0.0.1", "localhost:8000"), ("::1", "[::1]:8000")])
def test_local_mode_serves_local_requests(client: str, host: str) -> None:
    assert LOCAL.authenticate(request(client=client, host=host)).kind == "local"


@pytest.mark.parametrize(
    ("client", "host", "message"),
    [
        ("192.168.1.20", "localhost:8000", "answers only local requests"),
        (
            "127.0.0.1",
            "attacker.example:8000",
            "DNS-rebinding",
        ),  # a rebinding page: right address, wrong name
        ("testclient", "localhost", "answers only local requests"),  # not an IP at all
    ],
)
def test_local_mode_refuses(client: str, host: str, message: str) -> None:
    with pytest.raises(AuthError, match=message) as exc_info:
        LOCAL.authenticate(request(client=client, host=host))
    assert exc_info.value.status == 403


def test_host_name() -> None:
    assert host_name("LocalHost:8000") == "localhost"
    assert host_name("[::1]:8000") == "::1"
    assert host_name("127.0.0.1") == "127.0.0.1"


# -- rate limiting -----------------------------------------------------------------------------------


class Clock:
    def __init__(self, now: float = 1_000_040.0) -> None:  # 20 s into a window
        self.now = now

    def __call__(self) -> float:
        return self.now


async def test_memory_limiter_windows() -> None:
    clock = Clock()
    lim = MemoryLimiter(clock)
    verdicts = [await lim.hit("write:local", 2) for _ in range(3)]
    assert [v.allowed for v in verdicts] == [True, True, False]
    assert verdicts[2].retry_after_s == 40 and verdicts[1].remaining == 0
    assert (await lim.hit("write:key:other", 2)).allowed  # per principal
    clock.now += 40  # next window
    assert (await lim.hit("write:local", 2)).allowed


async def test_the_memory_limiter_forgets_finished_windows() -> None:
    clock = Clock()
    lim = MemoryLimiter(clock)
    await lim.hit("auth-fail:203.0.113.7", 5)
    await lim.hit("read:local", 5)
    clock.now += 60
    await lim.hit("read:local", 5)
    assert list(lim._counts) == ["read:local"]  # the address from the last minute is gone


class FakePipe:
    def __init__(self, store: dict[str, int], fail: bool) -> None:
        self.store, self.fail, self.ops = store, fail, []
        self.expiries: list[int] = []

    async def __aenter__(self) -> FakePipe:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def incr(self, key: str) -> FakePipe:
        self.ops.append(key)
        return self

    def expire(self, key: str, seconds: int) -> FakePipe:
        self.expiries.append(seconds)
        return self

    async def execute(self) -> list[Any]:
        if self.fail:
            raise ConnectionError("redis down")
        key = self.ops[0]
        self.store[key] = self.store.get(key, 0) + 1
        return [self.store[key], True]


class FakeRedis:
    def __init__(self, fail: bool = False) -> None:
        self.store: dict[str, int] = {}
        self.fail = fail

    def pipeline(self, transaction: bool = True) -> FakePipe:
        self.last = FakePipe(self.store, self.fail)
        return self.last


async def test_redis_limiter_counts_and_fails_open() -> None:
    redis = FakeRedis()
    lim = RedisLimiter(redis, Clock())
    assert [(await lim.hit("read:local", 1)).allowed for _ in range(2)] == [True, False]
    # 20 s into the minute: Redis deletes the counter a second after the minute ends
    assert redis.last.expiries == [41]
    down = RedisLimiter(FakeRedis(fail=True), Clock())
    assert all([(await down.hit("read:local", 1)).allowed for _ in range(3)])


# -- upload checks -----------------------------------------------------------------------------------


def docx_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    return buf.getvalue()


def test_check_file_accepts_matching_content() -> None:
    assert check_file("cv.pdf", b"%PDF-1.7 ...", "offer", 1000) == ".pdf"
    assert check_file("cv.docx", docx_bytes(), "profile", 10_000) == ".docx"
    assert check_file("offer.html", b"<html></html>", "offer", 1000) == ".html"


@pytest.mark.parametrize(
    ("name", "data", "purpose", "error"),
    [
        ("offer.exe", b"MZ", "offer", UnsupportedMediaError),
        ("offer.pdf", b"MZ\x90\x00", "offer", UnsupportedMediaError),  # renamed binary
        ("cv.docx", b"PK\x03\x04garbage", "profile", UnsupportedMediaError),
        ("notes.txt", b"\xff\xfe\x00b", "offer", UnsupportedMediaError),
        ("page.html", b"<html></html>", "profile", UnsupportedMediaError),  # HTML is for offers only
        ("empty.md", b"", "offer", InvalidInputError),
        ("big.md", b"x" * 1001, "offer", PayloadTooLargeError),
    ],
)
def test_check_file_refuses(name: str, data: bytes, purpose: Any, error: type[Exception]) -> None:
    with pytest.raises(error):
        check_file(name, data, purpose, 1000)


def test_safe_filename() -> None:
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\Users\\me\\CV (final).pdf") == "CV _final_.pdf"
    assert safe_filename("..") == "file"
    assert safe_filename(".hidden.md") == "hidden.md"


# -- local mode: cross-site requests and proxies (security review of specs/007) ---------------------------------

LOCAL = LocalAuthenticator(
    [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128")], {"localhost", "127.0.0.1", "::1"}
)


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},  # sandboxed iframe, file://
        {"Origin": "http://localhost.evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:3000"},
    ],
)
def test_local_mode_refuses_cross_site_changes(headers: dict[str, str]) -> None:
    with pytest.raises(AuthError) as err:
        LOCAL.authenticate(request(headers, method="POST"))
    assert err.value.status == 403 and "cross-site" in err.value.message
    LOCAL.authenticate(request(headers, method="GET"))  # reads stay possible (the browser hides the answer)


@pytest.mark.parametrize(
    "headers",
    [
        {},  # curl, scripts
        {"Origin": "http://localhost:8000", "Sec-Fetch-Site": "same-origin"},
        {"Origin": "http://localhost:3000"},  # the Next.js dev server proxying to the API
        {"Origin": "http://[::1]:8000", "Sec-Fetch-Site": "none"},
    ],
)
def test_local_mode_accepts_own_changes(headers: dict[str, str]) -> None:
    assert LOCAL.authenticate(request(headers, method="DELETE")).id == "local"


@pytest.mark.parametrize(
    ("headers", "ok"),
    [
        ({"X-Forwarded-For": "203.0.113.9"}, False),
        ({"X-Forwarded-For": "127.0.0.1, 203.0.113.9"}, False),
        ({"Forwarded": 'for="203.0.113.9:4711";proto=https'}, False),
        ({"X-Real-IP": "198.51.100.1"}, False),
        ({"Via": "1.1 nginx"}, False),
        ({"X-Forwarded-For": "::1"}, True),
        ({"Forwarded": "for=127.0.0.1"}, True),
    ],
)
def test_local_mode_behind_a_proxy(headers: dict[str, str], ok: bool) -> None:
    if ok:
        LOCAL.authenticate(request(headers))
    else:
        with pytest.raises(AuthError, match="proxy"):
            LOCAL.authenticate(request(headers))


@pytest.mark.parametrize(
    ("forwarded_host", "ok"),
    [
        ("localhost:3000", True),  # `pnpm dev` on this machine
        ("127.0.0.1:3000", True),
        ("evil.example:3000", False),  # DNS rebinding through the dev proxy (it rewrites Host)
        ("192.168.1.20:3000", False),  # another machine on the LAN reaching the dev server
        ("localhost:3000, evil.example", False),
    ],
)
def test_local_mode_checks_the_host_a_proxy_forwards(forwarded_host: str, ok: bool) -> None:
    """Next's dev proxy sends Host 127.0.0.1:8000 and the browser's Host as X-Forwarded-Host (spec 011 review)."""
    conn = request({"X-Forwarded-Host": forwarded_host}, host="127.0.0.1:8000")
    if ok:
        LOCAL.authenticate(conn)
    else:
        with pytest.raises(AuthError, match="Host"):
            LOCAL.authenticate(conn)


async def test_limiter_count_does_not_add_a_hit() -> None:
    lim = MemoryLimiter(Clock())
    assert await lim.count("authfail:1.2.3.4") == 0
    await lim.hit("authfail:1.2.3.4", 5)
    assert await lim.count("authfail:1.2.3.4") == 1 and await lim.count("authfail:1.2.3.4") == 1


def test_profile_text_documents_are_capped() -> None:
    big = b"x" * 1_000_001
    with pytest.raises(PayloadTooLargeError, match="1 MB"):
        check_file("notes.md", big, "profile", 10_000_000)
    assert check_file("offer.md", big, "offer", 10_000_000) == ".md"  # offers keep the upload limit


def test_admin_token_must_be_long() -> None:
    from pydantic import ValidationError

    from app.config import Settings

    with pytest.raises(ValidationError, match="16 characters"):
        Settings(_env_file=None, admin_token="s3cret")
    assert Settings(_env_file=None, admin_token="").admin_token is None
    token = Settings(_env_file=None, admin_token="x" * 16).admin_token
    assert token is not None and token.get_secret_value() == "x" * 16


# -- WebSocket handshakes (GraphQL subscriptions, specs/010 AC5) -------------------------------------------


def websocket(headers: dict[str, str] | None = None, client: str = "127.0.0.1") -> HTTPConnection:
    raw = [(b"host", b"localhost:8000")] + [
        (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()
    ]
    return HTTPConnection({"type": "websocket", "path": "/graphql", "headers": raw, "client": (client, 5000)})


def test_local_mode_refuses_cross_site_websockets() -> None:
    auth = LOCAL
    # a page on another site opening ws://localhost:8000/graphql to read a run's live draft
    with pytest.raises(AuthError) as err:
        auth.authenticate(websocket({"Origin": "https://evil.example"}))
    assert err.value.status == 403 and "cross-site" in err.value.message
    assert auth.authenticate(websocket({"Origin": "http://localhost:8000"})).id == "local"
    assert auth.authenticate(websocket()).id == "local"  # not a browser: no Origin


def test_presented_key_and_check_key() -> None:
    assert presented_key({"Authorization": f"Bearer {KEY}"}) == KEY
    assert presented_key({"x-api-key": f" {KEY} "}) == KEY
    assert presented_key({"authorization": "Basic abc"}) == ""
    auth = ApiKeyAuthenticator({"ci": KEY})
    assert auth.check_key(KEY).id == "key:ci"
    for bad in ("", KEY[:-1]):
        with pytest.raises(AuthError):
            auth.check_key(bad)
