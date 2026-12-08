"""FastAPI dependencies: services from ``app.state`` and the request guard (authentication + rate limit)."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from starlette.requests import HTTPConnection

from app.api.auth import Authenticator, AuthError, Principal
from app.api.ratelimit import Limiter
from app.audit import current_principal
from app.config import Settings
from app.services.applications import ApplicationService
from app.services.estimates import EstimateService
from app.services.metrics import MetricsService
from app.services.profile import ProfileService
from app.services.retention import RetentionService
from app.services.runs import RunManager
from app.services.uploads import UploadService

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _settings(request: Request) -> Settings:
    s: Settings = request.app.state.settings
    return s


def _runs(request: Request) -> RunManager:
    mgr: RunManager = request.app.state.runs
    return mgr


def _uploads(request: Request) -> UploadService:
    svc: UploadService = request.app.state.uploads
    return svc


def _applications(request: Request) -> ApplicationService:
    svc: ApplicationService = request.app.state.applications
    return svc


def _profile(request: Request) -> ProfileService:
    svc: ProfileService = request.app.state.profile
    return svc


def _retention(request: Request) -> RetentionService:
    svc: RetentionService = request.app.state.retention
    return svc


def _estimates(request: Request) -> EstimateService:
    svc: EstimateService = request.app.state.estimates
    return svc


def _metrics(request: Request) -> MetricsService:
    svc: MetricsService = request.app.state.metrics
    return svc


SettingsDep = Annotated[Settings, Depends(_settings)]
Runs = Annotated[RunManager, Depends(_runs)]
Uploads = Annotated[UploadService, Depends(_uploads)]
Applications = Annotated[ApplicationService, Depends(_applications)]
Profile = Annotated[ProfileService, Depends(_profile)]
Retention = Annotated[RetentionService, Depends(_retention)]
Estimates = Annotated[EstimateService, Depends(_estimates)]
Metrics = Annotated[MetricsService, Depends(_metrics)]


AUTH_FAILURES_PER_MINUTE = 20  # wrong API keys per client address
ADMIN_FAILURES_PER_MINUTE = 5  # wrong admin tokens per client address


def _client_ip(conn: HTTPConnection) -> str:
    return conn.client.host if conn.client else "unknown"


async def _too_many_failures(limiter: Limiter, key: str, limit: int) -> None:
    """Checked before the secret is compared, so a correct guess after the limit is refused too."""
    if await limiter.count(key) >= limit:
        raise HTTPException(
            429,
            "too many failed attempts from this address; try again in a minute",
            headers={"Retry-After": "60"},
        )


async def check_access(
    conn: HTTPConnection, write: bool, authenticate: Callable[[], Principal] | None = None
) -> Principal:
    """Who is calling (401/403 via ``AuthError``), then the per-principal limit (429); sets ``current_principal``.
    Shared by REST (``guard``) and GraphQL (HTTP and WebSocket). ``authenticate`` replaces the authenticator's own
    check (a key from a WebSocket ``connection_init`` payload); failed attempts are counted either way."""
    authenticator: Authenticator = conn.app.state.authenticator
    limiter: Limiter = conn.app.state.limiter
    fail_key = f"authfail:{_client_ip(conn)}"
    await _too_many_failures(limiter, fail_key, AUTH_FAILURES_PER_MINUTE)
    try:
        principal = authenticate() if authenticate else authenticator.authenticate(conn)
    except AuthError as exc:
        if exc.status == 401:
            await limiter.hit(fail_key, AUTH_FAILURES_PER_MINUTE)
        raise
    await charge(conn, principal, write)
    current_principal.set(principal.id)
    return principal


async def charge(conn: HTTPConnection, principal: Principal, write: bool, cost: int = 1) -> None:
    """Count ``cost`` requests against the principal's read or write budget (429 when it is spent). A GraphQL
    query that loads many run details costs more than one read (``app/graphql/context.py``)."""
    settings: Settings = conn.app.state.settings
    limiter: Limiter = conn.app.state.limiter
    limit = settings.rate_limit_writes_per_minute if write else settings.rate_limit_reads_per_minute
    for _ in range(max(1, cost)):
        verdict = await limiter.hit(f"{'write' if write else 'read'}:{principal.id}", limit)
        if not verdict.allowed:
            break
    if not verdict.allowed:
        raise HTTPException(
            429,
            f"too many {'changes' if write else 'requests'}: {limit} per minute; try again in {verdict.retry_after_s} s",
            headers={"Retry-After": str(verdict.retry_after_s), "X-RateLimit-Limit": str(limit)},
        )


async def guard(request: Request) -> Principal:
    """Every protected REST route. Async on purpose: the principal set here must be visible to the endpoint (same
    context, no thread pool)."""
    return await check_access(request, write=request.method not in SAFE_METHODS)


Guard = Depends(guard)


async def require_admin(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
    """``Authorization: Bearer <ADMIN_TOKEN>``; wrong tokens are counted per client address."""
    settings: Settings = request.app.state.settings
    token = settings.admin_token
    if not token:
        raise HTTPException(403, "admin endpoints are disabled (set ADMIN_TOKEN)")
    limiter: Limiter = request.app.state.limiter
    fail_key = f"adminfail:{_client_ip(request)}"
    await _too_many_failures(limiter, fail_key, ADMIN_FAILURES_PER_MINUTE)
    auth = authorization or ""
    given = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if not secrets.compare_digest(given.encode(), token.get_secret_value().encode()):
        await limiter.hit(fail_key, ADMIN_FAILURES_PER_MINUTE)
        raise HTTPException(401, "invalid admin token")
    current_principal.set("admin")
