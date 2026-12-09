"""Domain errors raised by services. REST maps them to HTTP statuses in one handler (``app/api/errors.py``),
GraphQL to error messages; the message is always a sentence a user can act on."""

from __future__ import annotations


class ServiceError(Exception):
    status = 400
    retry_after_s: int | None = None  # sent as ``Retry-After`` when set


class InvalidInputError(ServiceError):
    status = 422


class NotFoundError(ServiceError, LookupError):
    status = 404


class ConflictError(ServiceError):
    status = 409


class PayloadTooLargeError(ServiceError):
    status = 413


class UnsupportedMediaError(ServiceError):
    status = 415


class UpstreamError(ServiceError):
    """A dependency we call (an MCP server) failed."""

    status = 502


class ServiceUnavailableError(ServiceError):
    """A storage service failed for a moment (Blob Storage throttling or outage); the request may be retried."""

    status = 503
    retry_after_s = 60
