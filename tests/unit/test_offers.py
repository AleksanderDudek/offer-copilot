import json

import httpx
import pytest
import respx

from mcp_servers.offers.service import FetchPolicy, OfferFetchError, domain_allowed, fetch_offer, parse_offer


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
    assert set(tools) == {"fetch_offer", "parse_offer"}
    assert tools["fetch_offer"].inputSchema["required"] == ["url"]
    result = await server.mcp.call_tool("parse_offer", {"html": JSONLD_PAGE})
    structured = result[1] if isinstance(result, tuple) else result
    assert json.dumps(structured).find("Acme AI") != -1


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
