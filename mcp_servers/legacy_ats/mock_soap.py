"""Mock of the legacy ATS's SOAP endpoint (compose profile ``legacy``; tests use it in-process).

Plain Starlette and string templates — no SOAP framework, like the real thing probably wasn't. Data: the raw
rows of the CSV exports in ``LEGACY_MOCK_EXPORT_DIR`` (default ``deploy/legacy/export``), the newest row per
offer. ``LEGACY_MOCK_FAIL_EVERY=n`` makes every n-th call answer 503 (to watch retry and the circuit breaker).

    uv run uvicorn mcp_servers.legacy_ats.mock_soap:app --port 8180
"""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path
from xml.sax.saxutils import escape

from defusedxml import ElementTree as SafeET
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from app.config import ROOT

NS = "urn:legacy-ats:rekrutacja:v1"
SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
WSDL = Path(__file__).with_name("ats.wsdl")
FIELDS = ("NR_OFERTY", "STANOWISKO", "KOD_STATUSU", "DATA_ZMIANY", "UWAGI")
XML = "text/xml; charset=utf-8"


def load_records(directory: Path) -> dict[str, dict[str, str]]:
    records: dict[str, dict[str, str]] = {}
    for path in sorted(directory.glob("*.csv")):
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1250")
        for row in csv.DictReader(io.StringIO(text), delimiter=";"):
            ref = (row.get("NR_OFERTY") or "").strip().upper()
            if ref:
                records[ref] = {k: (row.get(k) or "").strip() for k in FIELDS}
    return records


def _wrap(body: str) -> str:
    return (
        f'<?xml version="1.0" encoding="utf-8"?><soapenv:Envelope xmlns:soapenv="{SOAP_ENV}" '
        f'xmlns:ats="{NS}"><soapenv:Body>{body}</soapenv:Body></soapenv:Envelope>'
    )


def _status(rec: dict[str, str]) -> str:
    inner = "".join(f"<ats:{k}>{escape(rec.get(k, ''))}</ats:{k}>" for k in FIELDS)
    return f"<ats:StatusAplikacji>{inner}</ats:StatusAplikacji>"


def fault(code: str, message: str, detail_code: str | None = None) -> Response:
    detail = f"<detail><ats:KOD>{detail_code}</ats:KOD></detail>" if detail_code else ""
    body = (
        f"<soapenv:Fault><faultcode>soapenv:{code}</faultcode><faultstring>{escape(message)}</faultstring>"
        f"{detail}</soapenv:Fault>"
    )
    return Response(_wrap(body), status_code=500, media_type=XML)


class MockAts:
    def __init__(self, export_dir: Path, fail_every: int = 0) -> None:
        self.export_dir = export_dir
        self.fail_every = fail_every
        self.calls = 0

    async def wsdl(self, request: Request) -> Response:
        return Response(WSDL.read_text(encoding="utf-8"), media_type=XML)

    async def soap(self, request: Request) -> Response:
        self.calls += 1
        if self.fail_every and self.calls % self.fail_every == 0:
            return Response("Service Temporarily Unavailable", status_code=503, media_type="text/plain")
        try:
            root = SafeET.fromstring(await request.body())
        except Exception:  # ParseError, or defusedxml refusing entities / DTDs
            return fault("Client", "malformed SOAP request")
        body = root.find(f"{{{SOAP_ENV}}}Body")
        if body is None or not len(body):
            return fault("Client", "SOAP request without a body")
        op = body[0]
        name = op.tag.rsplit("}", 1)[-1]
        records = load_records(self.export_dir)
        if name == "PobierzStatusAplikacji":
            ref = (op.findtext(f"{{{NS}}}NR_OFERTY") or "").strip().upper()
            if not ref:
                return fault("Client", "NR_OFERTY is required")
            rec = records.get(ref)
            if rec is None:
                return fault("Server", f"Brak aplikacji dla oferty {ref}", "BRAK_APLIKACJI")
            answer = (
                f"<ats:PobierzStatusAplikacjiResponse>{_status(rec)}</ats:PobierzStatusAplikacjiResponse>"
            )
            return Response(_wrap(answer), media_type=XML)
        if name == "ListaAplikacji":
            items = "".join(_status(r) for r in records.values())
            return Response(
                _wrap(f"<ats:ListaAplikacjiResponse>{items}</ats:ListaAplikacjiResponse>"), media_type=XML
            )
        return fault("Client", f"unknown operation {name}")


def create_app(export_dir: Path | None = None, fail_every: int | None = None) -> Starlette:
    mock = MockAts(
        export_dir or Path(os.environ.get("LEGACY_MOCK_EXPORT_DIR") or ROOT / "deploy" / "legacy" / "export"),
        int(os.environ.get("LEGACY_MOCK_FAIL_EVERY", "0")) if fail_every is None else fail_every,
    )

    async def ats(request: Request) -> Response:
        if request.method == "GET":
            return await mock.wsdl(request)
        return await mock.soap(request)

    app = Starlette(routes=[Route("/ats", ats, methods=["GET", "POST"])])
    app.state.mock = mock
    return app


app = create_app()
