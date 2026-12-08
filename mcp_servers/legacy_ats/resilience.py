"""Retry with backoff and a circuit breaker for calls to the legacy ATS.

Retry handles blips (a dropped connection, a 503 while the old app server restarts). The breaker handles
outages: after ``failure_threshold`` consecutive failed calls it opens and fails fast for ``reset_after_s``, so an
agent gets an immediate, readable "unavailable, try again in N s" instead of waiting out timeouts on every call
and the legacy system is not hammered while it recovers. After the pause one trial call is let through
(half-open): success closes the breaker, failure opens it again.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal

State = Literal["closed", "open", "half_open"]


class LegacyUnavailableError(RuntimeError):
    """The legacy system cannot be reached now; ``retry_after_s`` says when trying again makes sense."""

    def __init__(self, message: str, retry_after_s: float = 0.0) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class TransientError(RuntimeError):
    """A failure worth retrying (network error, 5xx, timeout)."""


@dataclass
class CircuitBreaker:
    name: str
    failure_threshold: int = 3
    reset_after_s: float = 30.0
    clock: Callable[[], float] = time.monotonic
    failures: int = 0
    opened_at: float | None = None
    _trial: bool = field(default=False, repr=False)

    @property
    def state(self) -> State:
        if self.opened_at is None:
            return "closed"
        return "half_open" if self.clock() - self.opened_at >= self.reset_after_s else "open"

    def before_call(self) -> bool:
        """Raise while open; returns True when this call is the half-open trial (pass it back on release)."""
        state = self.state
        if state == "open":
            assert self.opened_at is not None
            wait = self.reset_after_s - (self.clock() - self.opened_at)
            raise LegacyUnavailableError(
                f"{self.name} is unavailable after {self.failures} failed attempts; "
                f"not calling it for another {wait:.0f} s",
                retry_after_s=max(wait, 0.0),
            )
        if state == "half_open":
            if self._trial:  # one trial call at a time
                raise LegacyUnavailableError(f"{self.name} is being re-checked; try again shortly", 1.0)
            self._trial = True
            return True
        return False

    def success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self._trial = False

    def release(self, trial: bool) -> None:
        """A call ended without a verdict (cancelled): only the trial call frees the trial slot."""
        if trial:
            self._trial = False

    def failure(self, trial: bool = False) -> None:
        self.failures += 1
        if trial or self.failures >= self.failure_threshold:
            self.opened_at = self.clock()
        if trial:
            self._trial = False


async def call_with_retry[T](
    fn: Callable[[], Awaitable[T]],
    breaker: CircuitBreaker,
    *,
    attempts: int = 3,
    base_delay_s: float = 0.2,
    max_delay_s: float = 2.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Run ``fn`` through the breaker, retrying :class:`TransientError` with exponential backoff and jitter.

    Other exceptions (a SOAP fault, bad data) are the legacy system answering: they count as a success for the
    breaker and propagate at once.
    """
    last: TransientError | None = None
    for attempt in range(attempts):
        trial = breaker.before_call()
        try:
            result = await fn()
        except TransientError as exc:
            breaker.failure(trial)
            last = exc
            if attempt + 1 < attempts and breaker.state == "closed":
                delay = min(max_delay_s, base_delay_s * 2**attempt)
                await sleep(delay * (0.5 + random.random() / 2))  # noqa: S311 - jitter, not crypto
                continue
            break
        except Exception:
            breaker.success()
            raise
        except BaseException:  # cancelled: no verdict about the legacy system
            breaker.release(trial)
            raise
        breaker.success()
        return result
    assert last is not None
    raise LegacyUnavailableError(
        f"{breaker.name} did not answer after {attempt + 1} attempt(s): {last}",
        retry_after_s=breaker.reset_after_s if breaker.state != "closed" else 0.0,
    ) from last
