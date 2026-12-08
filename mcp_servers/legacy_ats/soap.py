"""Minimal SOAP 1.1 client for the legacy ATS (contract: ``ats.wsdl``).

Two operations, so no SOAP framework: envelopes are built from a template with escaped values and responses
are parsed with ``defusedxml`` (no entity expansion, no external entities — the response comes from a system we
do not control). Transport problems and server faults become :class:`TransientError` (retried by
:func:`call_with_retry`); client faults and "no such application" become readable errors for the agent.
"""

from __future__ import annotations

import re
from typing import Any
from xml.etree.ElementTree import Element
from xml.sax.saxutils import escape

import httpx
from defusedxml import ElementTree as SafeET

from mcp_servers.legacy_ats.resilience import TransientError

NS = "urn:legacy-ats:rekrutacja:v1"
SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
MAX_RESPONSE_BYTES = 1_000_000

_ENVELOPE = (
    '<?xml version="1.0" encoding="utf-8"?>'
    f'<soapenv:Envelope xmlns:soapenv="{SOAP_ENV}" xmlns:ats="{NS}">'
    "<soapenv:Header/><soapenv:Body><ats:{op}>{params}</ats:{op}></soapenv:Body></soapenv:Envelope>"
)


class LegacyNotFoundError(LookupError):
    """The ATS has no application for this reference."""


class LegacyRequestError(ValueError):
    """The ATS rejected the request (a client fault): retrying the same call will not help."""


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def envelope(operation: str, params: dict[str, str]) -> str:
    body = "".join(f"<ats:{k}>{escape(v)}</ats:{k}>" for k, v in params.items())
    return _ENVELOPE.format(op=operation, params=body)


def record(el: Element) -> dict[str, str | None]:
    """Child elements of a record as ``{LOCAL_NAME: text}``."""
    return {local(child.tag): (child.text or "").strip() or None for child in el}


_SAFE_CODE = re.compile(r"[^A-Za-z0-9_:.\-]")


def _code(value: str | None) -> str:
    """A fault code as shown in messages: identifier characters only, at most 40."""
    return _SAFE_CODE.sub("", (value or "").strip())[:40]


def parse_response(xml: bytes, operation: str) -> Element:
    """The ``<operation>Response`` element, or raise for a SOAP fault / malformed answer."""
    try:
        root = SafeET.fromstring(xml)
    except Exception as exc:  # ParseError, or a defusedxml refusal (entities, DTD)
        raise TransientError(f"legacy ATS returned malformed XML: {type(exc).__name__}") from exc
    body = root.find(f"{{{SOAP_ENV}}}Body")
    if body is None or not len(body):
        raise TransientError("legacy ATS returned a SOAP envelope without a body")
    first: Element = body[0]
    if local(first.tag) == "Fault":
        # Only codes reach our messages, never the faultstring: it is third-party text that would otherwise flow
        # into errors and warnings an agent reads (docs/mcp-standards.md, untrusted content).
        code = _code(first.findtext("faultcode"))
        detail = first.find("detail")
        detail_code = "" if detail is None else _code(detail.findtext(f"{{{NS}}}KOD"))
        if detail_code == "BRAK_APLIKACJI":
            raise LegacyNotFoundError("the ATS has no such application (BRAK_APLIKACJI)")
        if code.rsplit(":", 1)[-1].startswith("Client"):  # faultcode is a QName: soapenv:Client
            raise LegacyRequestError(f"legacy ATS rejected the request ({detail_code or code})")
        raise TransientError(f"legacy ATS server fault ({detail_code or code or 'no code'})")
    if local(first.tag) != f"{operation}Response":
        raise TransientError(f"unexpected SOAP response element {local(first.tag)!r}")
    return first


class SoapClient:
    def __init__(
        self, url: str, *, timeout_s: float = 10.0, transport: httpx.AsyncBaseTransport | None = None
    ):
        self.url = url
        self.timeout_s = timeout_s
        self._transport = transport

    async def call(self, operation: str, params: dict[str, str]) -> Element:
        headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{NS}#{operation}"'}
        kwargs: dict[str, Any] = {"timeout": self.timeout_s}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        try:
            async with (
                httpx.AsyncClient(**kwargs) as client,
                client.stream("POST", self.url, content=envelope(operation, params), headers=headers) as resp,
            ):
                body = bytearray()
                async for chunk in resp.aiter_bytes():  # stop reading at the cap, not after the whole body
                    body += chunk
                    if len(body) > MAX_RESPONSE_BYTES:
                        raise TransientError("legacy ATS response too large")
        except httpx.HTTPError as exc:  # connect errors, timeouts, protocol errors
            raise TransientError(f"legacy ATS unreachable: {type(exc).__name__}") from exc
        if "xml" not in resp.headers.get("content-type", ""):
            if 400 <= resp.status_code < 500:  # wrong URL or refused: retrying will not help
                raise LegacyRequestError(
                    f"legacy ATS answered HTTP {resp.status_code}: check LEGACY_ATS_SOAP_URL"
                )
            raise TransientError(f"legacy ATS answered HTTP {resp.status_code} without XML")
        return parse_response(bytes(body), operation)  # SOAP 1.1 faults arrive with HTTP 500
