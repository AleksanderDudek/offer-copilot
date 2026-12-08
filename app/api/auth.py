"""Who is calling: API keys, or local mode when no key is configured (specs/007, ADR-free: spec §9.1).

``Authenticator`` is the seam for OIDC later: it turns a request into a :class:`Principal` or raises
:class:`AuthError` with a status and a sentence that says what to do.
"""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

from app.config import Settings


@dataclass(frozen=True)
class Principal:
    id: str  # "key:<id>" for API keys, "local" in local mode
    kind: Literal["api_key", "local"]


@dataclass
class AuthError(Exception):
    status: int
    message: str
    headers: dict[str, str] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.message


class Authenticator(Protocol):
    def authenticate(self, conn: HTTPConnection) -> Principal: ...


def parse_api_keys(raw: str) -> dict[str, str]:
    """``id:key,id2:key2`` (a bare key gets the id ``default``) → {id: key}. Keys shorter than 16 characters are
    refused: they would be guessable."""
    keys: dict[str, str] = {}
    for item in (p.strip() for p in raw.split(",")):
        if not item:
            continue
        kid, sep, key = item.partition(":")
        if not sep:
            kid, key = "default", item
        kid, key = kid.strip(), key.strip()
        if len(key) < 16:
            raise ValueError(f"API key {kid!r} is shorter than 16 characters")
        if kid in keys:
            raise ValueError(f"API key id {kid!r} appears twice")
        keys[kid] = key
    return keys


class ApiKeyAuthenticator:
    def __init__(self, keys: dict[str, str]) -> None:
        if not keys:
            raise ValueError("no API keys")
        self._keys = [(kid, key.encode()) for kid, key in keys.items()]

    def authenticate(self, conn: HTTPConnection) -> Principal:
        return self.check_key(presented_key(conn.headers))

    def check_key(self, presented: str) -> Principal:
        """``presented`` from a header, or from a GraphQL WebSocket ``connection_init`` payload."""
        if not presented:
            raise AuthError(
                401,
                "missing API key: send `Authorization: Bearer <key>` or `X-API-Key: <key>`",
                {"WWW-Authenticate": 'Bearer realm="offer-copilot"'},
            )
        given = presented.encode()
        match = None
        for kid, key in self._keys:  # compare with every key: timing does not tell which one is close
            if hmac.compare_digest(given, key):
                match = kid
        if match is None:
            raise AuthError(401, "invalid API key", {"WWW-Authenticate": 'Bearer realm="offer-copilot"'})
        return Principal(f"key:{match}", "api_key")


KEY_FIELDS = ("authorization", "x-api-key")


def presented_key(headers: Mapping[str, Any]) -> str:
    """The key in ``Authorization: Bearer <key>`` or ``X-API-Key: <key>`` (any case of the names), or ''.

    Only those two names are read, only string values count (a WebSocket ``connection_init`` payload is any JSON),
    and a repeated header counts by its first value, as ``Headers.get`` reads it."""
    found: dict[str, str] = {}
    for name, value in headers.items():
        lowered = name.lower() if isinstance(name, str) else ""
        if lowered in KEY_FIELDS and isinstance(value, str) and lowered not in found:
            found[lowered] = value
    auth = found.get("authorization", "")
    return auth[7:].strip() if auth[:7].lower() == "bearer " else found.get("x-api-key", "").strip()


def host_name(host_header: str) -> str:
    """``localhost:8000`` → ``localhost``; ``[::1]:8000`` → ``::1``."""
    h = host_header.strip().lower()
    if h.startswith("["):
        return h[1 : h.find("]")] if "]" in h else h
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
FORWARDING_HEADERS = ("forwarded", "x-forwarded-for", "x-real-ip")


class LocalAuthenticator:
    """No keys configured: serve only clients on ``LOCAL_NETWORKS`` that address us by a ``LOCAL_HOSTS`` name.

    - The Host check stops a web page from reaching the API through DNS rebinding.
    - Changes (POST/PATCH/DELETE) must not come from another site: a page on the internet can send a "simple"
      cross-site request (e.g. a multipart upload) to 127.0.0.1 without a CORS preflight. ``Origin`` must be a
      local origin and ``Sec-Fetch-Site`` must not be ``cross-site``/``same-site`` when the browser sends them.
    - Behind a proxy every request looks local, so forwarded client addresses must be local too and ``Via``
      (a proxy says it is one) ends local mode: put API keys in front of anything that is exposed.
    - A forwarded Host (``X-Forwarded-Host``, set by the Next.js dev proxy) must be a local name as well.
    """

    def __init__(
        self, networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network], hosts: set[str]
    ) -> None:
        self.networks = networks
        self.hosts = {h.strip().lower().strip("[]") for h in hosts if h.strip()}

    def _local_ip(self, value: str) -> bool:
        try:
            addr = ipaddress.ip_address(value.strip().strip("[]").split("%")[0])
        except ValueError:
            return False
        return any(addr in net for net in self.networks)

    def _forwarded_for(self, conn: HTTPConnection) -> list[str]:
        out: list[str] = []
        for header in FORWARDING_HEADERS:
            for value in conn.headers.getlist(header):
                for part in value.split(","):
                    part = part.strip()
                    if header == "forwarded":  # for=192.0.2.1;proto=https
                        part = next(
                            (
                                kv.split("=", 1)[1].strip('"')
                                for kv in part.split(";")
                                if kv.strip().lower().startswith("for=")
                            ),
                            "",
                        )
                        part = part.rsplit(":", 1)[0] if part.count(":") == 1 else part  # 1.2.3.4:5678
                    out.append(part)
        return out

    def authenticate(self, conn: HTTPConnection) -> Principal:
        client = conn.client.host if conn.client else ""
        refuse_remote = (
            "this API runs in local mode (no API_KEYS) and answers only local requests; "
            "set API_KEYS to call it from another machine or through a proxy"
        )
        if not self._local_ip(client):
            raise AuthError(403, refuse_remote)
        if conn.headers.get("via") or not all(self._local_ip(a) for a in self._forwarded_for(conn)):
            raise AuthError(403, refuse_remote)
        # A local proxy (e.g. `pnpm dev`) rewrites Host and passes the browser's as X-Forwarded-Host: check both.
        forwarded = [p for v in conn.headers.getlist("x-forwarded-host") for p in v.split(",") if p.strip()]
        for host in [host_name(conn.headers.get("host", ""))] + [host_name(p) for p in forwarded]:
            if host not in self.hosts:
                raise AuthError(
                    403,
                    f"unexpected Host {host!r}: local mode answers only {', '.join(sorted(self.hosts))} "
                    "(DNS-rebinding protection); add the name to LOCAL_HOSTS or set API_KEYS",
                )
        # A WebSocket handshake is a GET, but it opens a two-way channel a page on another site could use to read
        # a run's events (cross-site WebSocket hijacking): it needs the same-origin check like a change does.
        if conn.scope["type"] == "websocket" or conn.scope.get("method", "GET") not in SAFE_METHODS:
            self._check_same_origin(conn)
        return Principal("local", "local")

    def _check_same_origin(self, conn: HTTPConnection) -> None:
        cross = "changes are accepted only from this app (cross-site request refused)"
        site = conn.headers.get("sec-fetch-site", "").lower()
        if site in ("cross-site", "same-site"):
            raise AuthError(403, cross)
        origin = conn.headers.get("origin")
        if origin is None:  # not a browser (curl, scripts) or a same-origin GET-like request
            return
        parsed = urlsplit(origin)
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "") not in self.hosts:
            raise AuthError(403, cross)


def authenticator_from_settings(settings: Settings) -> Authenticator:
    keys = parse_api_keys(settings.api_keys.get_secret_value()) if settings.api_keys else {}
    if keys:
        return ApiKeyAuthenticator(keys)
    networks = [
        ipaddress.ip_network(n.strip(), strict=False) for n in settings.local_networks.split(",") if n.strip()
    ]
    return LocalAuthenticator(networks, set(settings.local_hosts.split(",")))
