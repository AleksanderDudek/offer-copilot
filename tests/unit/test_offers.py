import json
import time

import httpx
import pytest
import respx

from mcp_servers.offers.service import (
    FetchPolicy,
    OfferFetchError,
    domain_allowed,
    fetch_offer,
    looks_like_html,
    parse_offer,
    parse_upload,
)
from retrieval.parsers import ParseError
from tests.doc_fixtures import make_pdf


async def public_resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


def policy(**kw: object) -> FetchPolicy:
    base: dict[str, object] = {"allowed_domains": ["justjoin.it", "example.com"], "resolver": public_resolver}
    base.update(kw)
    return FetchPolicy(**base)  # type: ignore[arg-type]


def test_domain_allowlist_includes_subdomains_only() -> None:
    assert domain_allowed("justjoin.it", ["justjoin.it"])
    assert domain_allowed("www.JustJoin.it.", ["justjoin.it"])
    assert not domain_allowed("evil-justjoin.it", ["justjoin.it"])
    assert not domain_allowed("justjoin.it.evil.com", ["justjoin.it"])


@pytest.mark.parametrize(
    ("url", "msg"),
    [
        ("ftp://justjoin.it/x", "only http"),
        ("https://user:pw@justjoin.it/x", "credentials"),
        ("https://other.com/job", "allowlist"),
        ("https:///nohost", "no host"),
    ],
)
async def test_url_validation(url: str, msg: str) -> None:
    with pytest.raises(OfferFetchError, match=msg):
        await fetch_offer(url, policy())


async def test_private_address_is_refused() -> None:
    async def internal(host: str) -> list[str]:
        return ["10.0.0.5"]

    with pytest.raises(OfferFetchError, match="non-public"):
        await fetch_offer("https://justjoin.it/x", policy(resolver=internal))


@respx.mock
async def test_fetch_ok_follows_allowed_redirect() -> None:
    respx.get("https://justjoin.it/a").mock(return_value=httpx.Response(301, headers={"location": "/b"}))
    respx.get("https://justjoin.it/b").mock(
        return_value=httpx.Response(200, html="<html><body>offer</body></html>")
    )
    got = await fetch_offer("https://justjoin.it/a", policy())
    assert got.final_url == "https://justjoin.it/b" and "offer" in got.html and got.status == 200


@respx.mock
async def test_redirect_to_foreign_domain_is_refused() -> None:
    respx.get("https://justjoin.it/a").mock(
        return_value=httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
    )
    with pytest.raises(OfferFetchError, match="allowlist"):
        await fetch_offer("https://justjoin.it/a", policy())


@respx.mock
async def test_redirect_loop_is_capped() -> None:
    respx.get("https://justjoin.it/loop").mock(
        return_value=httpx.Response(302, headers={"location": "/loop"})
    )
    with pytest.raises(OfferFetchError, match="too many redirects"):
        await fetch_offer("https://justjoin.it/loop", policy(max_redirects=2))


@respx.mock
async def test_size_limit_declared_and_streamed() -> None:
    respx.get("https://justjoin.it/big").mock(
        return_value=httpx.Response(200, headers={"content-length": "999999999", "content-type": "text/html"})
    )
    with pytest.raises(OfferFetchError, match="larger than"):
        await fetch_offer("https://justjoin.it/big", policy())

    def stream_body(request: httpx.Request) -> httpx.Response:
        async def chunks():  # type: ignore[no-untyped-def]
            for _ in range(10):
                yield b"x" * 1000

        return httpx.Response(200, headers={"content-type": "text/html"}, content=chunks())

    respx.get("https://justjoin.it/stream").mock(side_effect=stream_body)
    with pytest.raises(OfferFetchError, match="larger than"):
        await fetch_offer("https://justjoin.it/stream", policy(max_bytes=5000))


@respx.mock
async def test_timeout_http_error_and_content_type() -> None:
    respx.get("https://justjoin.it/slow").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(OfferFetchError, match="timed out"):
        await fetch_offer("https://justjoin.it/slow", policy())
    respx.get("https://justjoin.it/gone").mock(return_value=httpx.Response(404))
    with pytest.raises(OfferFetchError, match="HTTP 404"):
        await fetch_offer("https://justjoin.it/gone", policy())
    respx.get("https://justjoin.it/pdf").mock(
        return_value=httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
    )
    with pytest.raises(OfferFetchError, match="content type"):
        await fetch_offer("https://justjoin.it/pdf", policy())


JSONLD_PAGE = """<html><head><title>x</title>
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[
 {"@type":"Organization","name":"Ignore me"},
 {"@type":"JobPosting","title":"Senior Agentic AI Engineer","datePosted":"2026-11-20",
  "description":"<p>Build <b>multi-agent</b> systems with Claude.</p><ul><li>Python</li><li>MCP</li></ul>",
  "hiringOrganization":{"@type":"Organization","name":"Acme AI"},
  "jobLocationType":"TELECOMMUTE",
  "jobLocation":[{"@type":"Place","address":{"addressLocality":"Warszawa"}}],
  "employmentType":["CONTRACTOR","FULL_TIME"],
  "skills":"Python, LangGraph, MCP",
  "baseSalary":{"@type":"MonetaryAmount","currency":"PLN","value":{"minValue":25000,"maxValue":32000,"unitText":"MONTH"}}}
]}</script></head><body><nav>menu</nav><main>ignored</main></body></html>"""


def test_parse_jsonld_job_posting() -> None:
    p = parse_offer(JSONLD_PAGE, "https://justjoin.it/x")
    assert p.source == "json-ld"
    assert (p.title, p.company, p.location, p.remote) == (
        "Senior Agentic AI Engineer",
        "Acme AI",
        "Warszawa",
        True,
    )
    assert p.salary == "25000-32000 PLN / MONTH"
    assert p.skills == ["Python", "LangGraph", "MCP"]
    assert "multi-agent" in p.text and "Company: Acme AI" in p.text and "<b>" not in p.text
    assert p.employment_type == "CONTRACTOR, FULL_TIME" and "Employment type: CONTRACTOR, FULL_TIME" in p.text


def test_parse_html_fallback_drops_chrome() -> None:
    html = """<html><head><meta property="og:title" content="Python Dev"><style>.a{}</style></head>
    <body><header>Login</header><nav>Jobs</nav><main><h1>Python Dev</h1><p>We   need   Python.</p>
    <script>track()</script></main><footer>cookies</footer></body></html>"""
    p = parse_offer(html)
    assert p.source == "html" and p.title == "Python Dev"
    assert "We need Python." in p.text
    for noise in ("Login", "Jobs", "track()", "cookies"):
        assert noise not in p.text


def test_parse_truncates_huge_pages() -> None:
    p = parse_offer("<html><body><main>" + ("word " * 20000) + "</main></body></html>")
    assert p.truncated and p.text.endswith("[…truncated]")


def test_bad_jsonld_is_ignored() -> None:
    p = parse_offer('<script type="application/ld+json">{broken</script><body><p>Text</p></body>')
    assert p.source == "html" and "Text" in p.text


async def test_mcp_tools_registered_with_schemas() -> None:
    from mcp_servers.offers import server

    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert set(tools) == {"fetch_offer", "parse_document", "parse_offer"}
    assert tools["fetch_offer"].inputSchema["required"] == ["url"]
    assert "required" not in tools["parse_document"].inputSchema  # html | file_ref, checked in the tool
    assert "Deprecated" in (tools["parse_offer"].description or "")
    for tool, args in (("parse_offer", {"html": JSONLD_PAGE}), ("parse_document", {"html": JSONLD_PAGE})):
        result = await server.mcp.call_tool(tool, args)
        structured = result[1] if isinstance(result, tuple) else result
        assert json.dumps(structured).find("Acme AI") != -1


@pytest.mark.parametrize("args", [{}, {"html": "<p>x</p>", "file_ref": "up_1"}])
async def test_parse_document_needs_exactly_one_input(args: dict[str, str]) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from mcp_servers.offers import server

    with pytest.raises(ToolError, match="exactly one"):
        await server.parse_document(**args)


def test_parse_upload_formats() -> None:
    pdf = parse_upload(make_pdf([["Senior Data Engineer", "Spark, Airflow, dbt. Remote."]]), "offer.pdf")
    assert (pdf.source, pdf.format, pdf.filename) == ("document", "pdf", "offer.pdf")
    assert "Spark, Airflow" in pdf.text
    saved = parse_upload(JSONLD_PAGE.encode(), "saved-page.html")
    assert saved.source == "json-ld" and saved.company == "Acme AI" and saved.filename == "saved-page.html"
    sniffed = parse_upload(b"<!DOCTYPE html><html><body><main><h1>Dev</h1></main></body></html>", "offer.txt")
    assert sniffed.source == "html" and sniffed.title == "Dev"
    md = parse_upload(b"# Backend Engineer\n\nGo, gRPC, Kubernetes.", "offer.md")
    assert md.format == "markdown" and "gRPC" in md.text
    with pytest.raises(ParseError, match="no text layer"):
        parse_upload(make_pdf([[]]), "scan.pdf")


def test_a_parsed_upload_is_reused_for_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another run on the same file does not pay for its analysis again (Document Intelligence bills per page)."""
    from mcp_servers.offers import service

    parsed: list[str] = []
    real = service.parse_file_bytes

    def counting(data: bytes, filename: str, chain: object) -> object:
        parsed.append(filename)
        return real(data, filename, chain)  # type: ignore[arg-type]

    monkeypatch.setattr(service, "parse_file_bytes", counting)
    pdf = make_pdf([["Senior Data Engineer", "Spark, Airflow, dbt. Remote."]])
    first, again = parse_upload(pdf, "offer.pdf"), parse_upload(pdf, "offer.pdf")
    assert parsed == ["offer.pdf"] and first == again and first is not again
    parse_upload(pdf, "renamed.pdf")  # the name is in the result and its errors: part of the key
    parse_upload(pdf, "offer.pdf", ("builtin", "builtin"))  # another `parsers.prefer` may read it differently
    assert parsed == ["offer.pdf", "renamed.pdf", "offer.pdf"]

    monkeypatch.setattr(service, "PARSED_CACHE_SIZE", 1)
    parse_upload(pdf, "third.pdf")
    parse_upload(pdf, "renamed.pdf")  # pushed out by the bound
    monkeypatch.setattr(service, "PARSED_TTL_S", 0.0)
    parse_upload(pdf, "renamed.pdf")  # expired
    assert parsed[3:] == ["third.pdf", "renamed.pdf", "renamed.pdf"]

    with pytest.raises(ParseError):
        parse_upload(make_pdf([[]]), "scan.pdf")
    with pytest.raises(ParseError):
        parse_upload(make_pdf([[]]), "scan.pdf")  # a failure is not remembered: tried again
    assert parsed[-2:] == ["scan.pdf", "scan.pdf"]


def test_expired_uploads_leave_even_when_no_one_asks_for_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hour is a retention promise (docs/governance/data-retention.md), not only a freshness rule."""
    from mcp_servers.offers import service

    clock = [1000.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: clock[0])
    pdf = make_pdf([["Senior Data Engineer", "Spark, Airflow, dbt. Remote."]])
    parse_upload(pdf, "first.pdf")
    clock[0] += service.PARSED_TTL_S + 1
    parse_upload(pdf, "second.pdf")
    assert [key[1] for key in service._parsed] == ["second.pdf"]


def test_a_result_reached_while_a_parser_was_down_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """With Document Intelligence first and briefly down, the built-in text is used now, and the next run asks
    Document Intelligence again instead of reusing the fallback's text for an hour."""
    from mcp_servers.offers import service
    from retrieval import parsers

    class Down:
        name = "flaky-ocr"
        formats = frozenset({"pdf"})
        calls = 0

        def parse(self, data: bytes, filename: str) -> parsers.ParsedDocument:
            Down.calls += 1
            raise parsers.TryNextParser("down", reason="TimeoutError", transient=True)

    monkeypatch.setattr(service, "build_parsers", lambda prefer: (Down(), *parsers.DEFAULT_PARSERS))
    pdf = make_pdf([["Senior Data Engineer", "Spark, Airflow, dbt. Remote."]])
    assert "Spark" in parse_upload(pdf, "offer.pdf").text
    parse_upload(pdf, "offer.pdf")
    assert Down.calls == 2 and not service._parsed


def test_html_sniffing_is_linear_on_hostile_comments() -> None:
    assert looks_like_html(b"<!-- c --><!-- d -->\n<!DOCTYPE html><html></html>", "offer.txt")
    started = time.monotonic()
    assert not looks_like_html(b"<!---->" * 290 + b"x", "offer.md")  # exponential before the atomic group
    assert time.monotonic() - started < 0.5


class _Stream:
    def __init__(self, ip: str) -> None:
        self.ip = ip

    def get_extra_info(self, key: str) -> object:
        return (self.ip, 443) if key == "server_addr" else None


@respx.mock
async def test_dns_rebinding_is_caught_at_connect_time() -> None:
    # The name passed the resolver check (public), but the connection landed on a private address.
    respx.get("https://justjoin.it/x").mock(
        return_value=httpx.Response(
            200, html="<p>secret</p>", extensions={"network_stream": _Stream("10.1.2.3")}
        )
    )
    with pytest.raises(OfferFetchError, match="non-public"):
        await fetch_offer("https://justjoin.it/x", policy())


async def test_uploaded_scans_and_profile_scans_use_the_configured_parsers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    """specs/015 AC9: ``DOCUMENT_PARSERS`` decides for mcp-offers' ``parse_document(file_ref)`` and the profile
    ingest alike; with ``builtin,azure_document_intelligence`` a scan (no text layer) goes to Azure."""
    from pathlib import Path

    from mcp_servers.offers import server
    from retrieval import parsers
    from retrieval.azure.parser import AzureDocumentIntelligenceParser
    from retrieval.chunking import load_doc
    from retrieval.config import get_retrieval_config
    from tests.azure_fakes import FakeDocumentIntelligenceClient

    fake = FakeDocumentIntelligenceClient()
    monkeypatch.setenv("DOCUMENT_PARSERS", "builtin,azure_document_intelligence")
    monkeypatch.setattr(
        AzureDocumentIntelligenceParser,
        "from_settings",
        classmethod(lambda cls, s: cls(fake, timeout_s=0.01)),
    )
    get_retrieval_config.cache_clear()
    parsers.build_parsers.cache_clear()
    scan = make_pdf([[]])

    async def read_upload(file_ref: str) -> tuple[bytes, str]:
        return scan, "scan.pdf"

    monkeypatch.setattr(server, "read_upload", read_upload)
    try:
        parsed = await server.parse_document(file_ref="up_scan")
        assert (parsed.source, parsed.format) == ("document", "pdf")
        assert "Spark, Airflow" in parsed.text and "<table>" not in parsed.text

        root = Path(str(tmp_path))
        (root / "cv-scan.pdf").write_bytes(scan)
        doc = load_doc(root / "cv-scan.pdf", root)
        assert doc.metadata["parser"] == "azure-document-intelligence"
        assert len(fake.calls) == 2
    finally:
        get_retrieval_config.cache_clear()
        parsers.build_parsers.cache_clear()
