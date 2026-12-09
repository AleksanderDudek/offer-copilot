"""Fetching and parsing job offers. No LLM here: deterministic and fast.

``fetch_offer`` is the only network access an agent has, so it is defensive:
http(s) only, domain allowlist checked on *every* redirect hop, hosts resolving to private/loopback
addresses refused (SSRF), body streamed and capped, short timeout.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel
from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from retrieval.parsers import ParseError, build_parsers
from retrieval.parsers import parse_document as parse_file_bytes

ALLOWED_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/json",
    "application/ld+json",
)
MAX_TEXT_CHARS = 40_000
USER_AGENT = "OfferCopilot/0.1 (+personal job-application assistant)"

Resolver = Callable[[str], Awaitable[list[str]]]


class OfferFetchError(ValueError):
    """Readable reason the offer could not be fetched (returned to the agent as a tool error)."""


class FetchedOffer(BaseModel):
    url: str
    final_url: str
    status: int
    content_type: str
    bytes: int
    html: str


class ParsedOffer(BaseModel):
    url: str | None = None
    source: Literal["json-ld", "html", "document"]
    format: str = "html"  # html | pdf | docx | markdown | text
    filename: str | None = None
    title: str | None = None
    company: str | None = None
    location: str | None = None
    salary: str | None = None
    employment_type: str | None = None
    remote: bool | None = None
    date_posted: str | None = None
    skills: list[str] = []
    text: str
    truncated: bool = False


@dataclass
class FetchPolicy:
    allowed_domains: list[str]
    max_bytes: int = 2_000_000
    timeout_s: float = 15.0
    max_redirects: int = 5
    check_dns: bool = True
    resolver: Resolver | None = field(default=None, repr=False)


def domain_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in allowed)


async def _default_resolver(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


async def _validate_url(url: str, policy: FetchPolicy) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise OfferFetchError(f"only http(s) URLs are allowed, got {parts.scheme or 'none'!r}")
    if parts.username or parts.password:
        raise OfferFetchError("URLs with credentials are not allowed")
    host = parts.hostname or ""
    if not host:
        raise OfferFetchError("URL has no host")
    if not domain_allowed(host, policy.allowed_domains):
        raise OfferFetchError(
            f"domain {host!r} is not on the allowlist (OFFERS_ALLOWED_DOMAINS); paste the offer text instead"
        )
    if policy.check_dns:
        resolver = policy.resolver or _default_resolver
        try:
            ips = await resolver(host)
        except OSError as exc:
            raise OfferFetchError(f"cannot resolve {host!r}: {exc}") from exc
        if not ips or not all(_is_public(ip) for ip in ips):
            raise OfferFetchError(f"{host!r} resolves to a non-public address; refusing to fetch")
    return url


def _peer_ip(resp: httpx.Response) -> str | None:
    stream = resp.extensions.get("network_stream")
    addr = stream.get_extra_info("server_addr") if stream is not None else None
    return str(addr[0]) if addr else None


async def fetch_offer(url: str, policy: FetchPolicy, client: httpx.AsyncClient | None = None) -> FetchedOffer:
    own_client = client is None
    http = client or httpx.AsyncClient(
        timeout=policy.timeout_s, follow_redirects=False, headers={"User-Agent": USER_AGENT}
    )
    try:
        # One deadline for the whole fetch (redirects included): per-read timeouts alone let a slow drip run long.
        async with asyncio.timeout(policy.timeout_s * 2):
            return await _fetch(http, url, policy)
    except TimeoutError as exc:
        raise OfferFetchError(f"timed out after {policy.timeout_s * 2:.0f}s fetching {url}") from exc
    finally:
        if own_client:
            await http.aclose()


async def _fetch(http: httpx.AsyncClient, url: str, policy: FetchPolicy) -> FetchedOffer:
    current = url.strip()
    for _hop in range(policy.max_redirects + 1):
        await _validate_url(current, policy)
        try:
            async with http.stream("GET", current, timeout=policy.timeout_s) as resp:
                # DNS rebinding: the host may resolve differently at connect time than when it was checked.
                peer = _peer_ip(resp)
                if policy.check_dns and peer and not _is_public(peer):
                    raise OfferFetchError(f"{current} connected to a non-public address; refusing")
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise OfferFetchError(f"redirect without Location from {current}")
                    current = urljoin(current, location)
                    continue
                if resp.status_code >= 400:
                    raise OfferFetchError(f"offer page returned HTTP {resp.status_code}")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype and not ctype.startswith(ALLOWED_CONTENT_TYPES):
                    raise OfferFetchError(f"unsupported content type {ctype!r}")
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > policy.max_bytes:
                    raise OfferFetchError(f"page is larger than {policy.max_bytes} bytes")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > policy.max_bytes:
                        raise OfferFetchError(f"page is larger than {policy.max_bytes} bytes")
                return FetchedOffer(
                    url=url,
                    final_url=current,
                    status=resp.status_code,
                    content_type=ctype or "text/html",
                    bytes=len(body),
                    html=bytes(body).decode(resp.encoding or "utf-8", errors="replace"),
                )
        except httpx.TimeoutException as exc:
            raise OfferFetchError(f"timed out after {policy.timeout_s:.0f}s fetching {current}") from exc
        except httpx.HTTPError as exc:
            raise OfferFetchError(f"network error fetching {current}: {type(exc).__name__}") from exc
    raise OfferFetchError(f"too many redirects (>{policy.max_redirects})")


# --------------------------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------------------------

_DROP_TAGS = ("script", "style", "noscript", "svg", "nav", "footer", "header", "form", "iframe", "button")
_BLANKS = re.compile(r"\n\s*\n\s*\n+")
_SPACES = re.compile(r"[ \t ]+")


def _clean_text(text: str) -> str:
    lines = [_SPACES.sub(" ", line).strip() for line in text.splitlines()]
    return _BLANKS.sub("\n\n", "\n".join(lines)).strip()


def html_to_text(html: str) -> str:
    tree = HTMLParser(html)
    for tag in _DROP_TAGS:
        for node in tree.css(tag):
            node.decompose()
    root: Node | None = tree.css_first("main") or tree.css_first("article") or tree.body or tree.root
    return _clean_text(root.text(separator="\n") if root else "")


def _iter_jsonld(tree: HTMLParser) -> Iterator[dict[str, Any]]:
    for node in tree.css('script[type="application/ld+json"]'):
        try:
            data = json.loads(node.text() or "", strict=False)
        except ValueError:
            continue
        stack: list[Any] = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                if "@graph" in item:
                    stack.append(item["@graph"])
                yield item


def _is_job_posting(item: dict[str, Any]) -> bool:
    t = item.get("@type")
    return t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)


def _name(value: Any) -> str | None:
    if isinstance(value, dict):
        return value.get("name") or None
    if isinstance(value, str):
        return value or None
    if isinstance(value, list) and value:
        return _name(value[0])
    return None


def _salary_text(base: Any) -> str | None:
    items = base if isinstance(base, list) else [base]
    parts: list[str] = []
    for s in items:
        if not isinstance(s, dict):
            continue
        cur = s.get("currency") or ""
        val = s.get("value")
        if isinstance(val, dict):
            lo, hi, unit = val.get("minValue"), val.get("maxValue"), val.get("unitText") or ""
            rng = (
                f"{lo}-{hi}" if lo is not None and hi is not None else str(val.get("value") or lo or hi or "")
            )
            parts.append(f"{rng} {cur} / {unit}".strip(" /"))
        elif val is not None:
            parts.append(f"{val} {cur}".strip())
    return "; ".join(p for p in parts if p) or None


def _location(item: dict[str, Any]) -> str | None:
    loc = item.get("jobLocation")
    locs = loc if isinstance(loc, list) else [loc]
    out: list[str] = []
    for entry in locs:
        if isinstance(entry, dict):
            addr = entry.get("address")
            if isinstance(addr, dict):
                city = addr.get("addressLocality") or addr.get("addressRegion")
                if city:
                    out.append(str(city))
    return ", ".join(dict.fromkeys(out)) or None


def _skills(value: Any) -> list[str]:
    if isinstance(value, str):
        return [s.strip() for s in re.split(r"[,;\n]", value) if s.strip()]
    if isinstance(value, list):
        return [str(_name(v) or v).strip() for v in value if v]
    return []


def _truncate(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_TEXT_CHARS:
        return text, False
    return text[:MAX_TEXT_CHARS] + "\n[…truncated]", True


def parse_offer(html: str, url: str | None = None) -> ParsedOffer:
    tree = HTMLParser(html)
    posting = next((i for i in _iter_jsonld(tree) if _is_job_posting(i)), None)
    if posting is not None:
        description = posting.get("description") or ""
        desc_text = html_to_text(description) if "<" in description else _clean_text(description)
        skills = _skills(posting.get("skills"))
        remote_flag = posting.get("jobLocationType") == "TELECOMMUTE"
        emp = posting.get("employmentType")
        emp_text = ", ".join(str(e) for e in emp) if isinstance(emp, list) else (str(emp) if emp else None)
        header = [
            str(posting.get("title") or ""),
            f"Company: {_name(posting.get('hiringOrganization'))}"
            if posting.get("hiringOrganization")
            else "",
            f"Location: {_location(posting)}" if _location(posting) else "",
            "Remote: yes" if remote_flag else "",
            f"Salary: {_salary_text(posting.get('baseSalary'))}" if posting.get("baseSalary") else "",
            f"Employment type: {emp_text}" if emp_text else "",
            f"Skills: {', '.join(skills)}" if skills else "",
        ]
        text, truncated = _truncate(_clean_text("\n".join(h for h in header if h) + "\n\n" + desc_text))
        return ParsedOffer(
            url=url,
            source="json-ld",
            title=posting.get("title"),
            company=_name(posting.get("hiringOrganization")),
            location=_location(posting),
            salary=_salary_text(posting.get("baseSalary")),
            employment_type=emp_text,
            remote=remote_flag or None,
            date_posted=posting.get("datePosted"),
            skills=skills,
            text=text,
            truncated=truncated,
        )

    og_title = tree.css_first('meta[property="og:title"]')
    h1 = tree.css_first("h1")
    title_node = tree.css_first("title")
    title = (
        (og_title.attributes.get("content") if og_title else None)
        or (h1.text(strip=True) if h1 else None)
        or (title_node.text(strip=True) if title_node else None)
    )
    text, truncated = _truncate(html_to_text(html))
    return ParsedOffer(url=url, source="html", title=title, text=text, truncated=truncated)


# Atomic group: a comment, once matched, is never re-split. Without it ``.*?`` can stretch across ``-->`` and
# leading comments backtrack exponentially (an upload is untrusted: hundreds of ``<!---->`` would hang a worker).
_HTML_START = re.compile(
    rb"^\s*(?:(?><!--.*?-->)\s*)*<(?:!doctype\s+html|html|head|body)\b", re.IGNORECASE | re.DOTALL
)


def looks_like_html(data: bytes, filename: str) -> bool:
    return filename.lower().endswith((".html", ".htm")) or bool(_HTML_START.match(data[:2048]))


PARSED_CACHE_SIZE = 32
PARSED_TTL_S = 3600.0
# Parsed documents by (content hash, file name, parser order): a second run on the same upload does not pay for its
# analysis (Azure Document Intelligence bills per page) again. Bounded, an hour at most, in this process only.
_parsed: OrderedDict[tuple[str, str, tuple[str, ...]], tuple[float, ParsedOffer]] = OrderedDict()
_parsed_lock = threading.Lock()  # parse_upload runs in worker threads


def clear_parsed_uploads() -> None:
    with _parsed_lock:
        _parsed.clear()


def _expire() -> None:
    """Drop every entry past its hour, not only the one asked for: an offer's text (a recruiter's contact details
    among it) must not stay because no one uploaded that file again. Call with the lock held."""
    now = time.monotonic()
    for key in [k for k, (at, _) in _parsed.items() if now - at > PARSED_TTL_S]:
        del _parsed[key]


def _cached(key: tuple[str, str, tuple[str, ...]]) -> ParsedOffer | None:
    with _parsed_lock:
        _expire()
        hit = _parsed.get(key)
        if hit is None:
            return None
        _parsed.move_to_end(key)
        return hit[1].model_copy(deep=True)


def _remember(key: tuple[str, str, tuple[str, ...]], offer: ParsedOffer) -> None:
    with _parsed_lock:
        _expire()
        _parsed[key] = (time.monotonic(), offer.model_copy(deep=True))
        _parsed.move_to_end(key)
        while len(_parsed) > PARSED_CACHE_SIZE:
            _parsed.popitem(last=False)


def parse_upload(data: bytes, filename: str, prefer: tuple[str, ...] = ("builtin",)) -> ParsedOffer:
    """An uploaded offer file: saved web pages go through :func:`parse_offer` (JSON-LD first), PDF / DOCX /
    Markdown / text through the document parsers (a recent result of the same file is reused). Raises
    :class:`retrieval.parsers.ParseError`."""
    if looks_like_html(data, filename):
        offer = parse_offer(data.decode("utf-8", errors="replace"))
        return offer.model_copy(update={"filename": filename})
    key = (hashlib.sha256(data).hexdigest(), filename, prefer)
    if (hit := _cached(key)) is not None:
        return hit
    offer, settled = _parse_document_upload(data, filename, prefer)
    if (
        settled
    ):  # a result reached because a preferred parser was briefly down is not kept: next time it may answer
        _remember(key, offer)
    return offer


def _parse_document_upload(data: bytes, filename: str, prefer: tuple[str, ...]) -> tuple[ParsedOffer, bool]:
    doc = parse_file_bytes(data, filename, build_parsers(prefer))
    text, truncated = _truncate(_clean_text(doc.text))
    if not text.strip():
        raise ParseError(f"{filename}: no text found (a scanned PDF needs OCR)")
    offer = ParsedOffer(
        source="document",
        format=str(doc.metadata.get("format", "text")),
        filename=filename,
        title=doc.title,
        text=text,
        truncated=truncated,
    )
    return offer, not doc.metadata.get("after_transient_failure")
