"""Azure AI Document Intelligence as a document parser (specs/015 T4, AC7–AC9).

The ``prebuilt-layout`` model reads PDF and DOCX (OCR for scans, reading order, tables) and returns Markdown. That
Markdown carries HTML — ``<table>`` for tables, ``<!-- PageBreak -->`` and ``<!-- PageHeader="…" -->`` comments,
``<figure>``, ``:selected:`` marks — which :func:`normalise` turns into the plain Markdown the chunkers and the offer
analyst expect: pipe tables, no comments, no tags.

The client is the SDK's sync one: the ingest and ``mcp-offers`` already parse in a worker thread. A service failure
(HTTP error, throttling after the SDK's retries, a timeout) raises :class:`~retrieval.parsers.TryNextParser`, so the
next parser in ``parsers.prefer`` reads the file; the message names the file and what to do, never the service's
response.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from retrieval.azure.common import credential_for, describe, require_sdk
from retrieval.parsers import (
    MAX_PDF_PAGES,
    MIN_TEXT_CHARS,
    ParsedDocument,
    ParseError,
    TryNextParser,
    clean_text,
    table_markdown,
)

if TYPE_CHECKING:
    from retrieval.azure.settings import AzureSettings

MODEL_ID = "prebuilt-layout"
ANALYSIS_TIMEOUT_S = 60.0  # waiting for the analysis result; the next parser takes over after it
RETRIES = 3  # the SDK's retry policy (429 and 5xx); the default (10) would hold a request for minutes

_MARKS = (":selected:", ":unselected:")
# an opening, closing or self-closing tag; [^<>]* stops at the next '<', so a stray '<' costs no backtracking
_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>")


def _drop_comments(text: str) -> str:
    """Remove ``<!-- … -->`` (page breaks, headers, footers, numbers) in one pass. After an unclosed one there is
    no closer left, so the remaining openers go and the text after them stays."""
    out: list[str] = []
    i = 0
    while (start := text.find("<!--", i)) != -1:
        out.append(text[i:start])
        end = text.find("-->", start + 4)
        if end == -1:
            out.append(text[start:].replace("<!--", ""))
            return "".join(out)
        i = end + 3
    out.append(text[i:])
    return "".join(out)


def _table_rows(fragment: str) -> list[list[str]]:
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(fragment)
    return [[cell.text(separator=" ", strip=True) for cell in row.css("th, td")] for row in tree.css("tr")]


def _tables_to_pipes(text: str) -> str:
    out: list[str] = []
    lower = text.lower()
    i = 0
    while (start := lower.find("<table", i)) != -1:
        end = lower.find("</table>", start)
        if end == -1:
            break
        end += len("</table>")
        out.append(text[i:start])
        out.append("\n\n" + "\n".join(table_markdown(_table_rows(text[start:end]))) + "\n\n")
        i = end
    out.append(text[i:])
    return "".join(out)


def normalise(markdown: str) -> str:
    """The layout model's Markdown → plain Markdown: tables as pipe tables, comments, selection marks and other
    tags removed (their text stays)."""
    text = _tables_to_pipes(_drop_comments(markdown))
    for mark in _MARKS:
        text = text.replace(mark, "")
    return clean_text(_TAG.sub("", text))


class AzureDocumentIntelligenceParser:
    name = "azure-document-intelligence"
    formats = frozenset({"pdf", "docx"})

    def __init__(
        self, client: Any, timeout_s: float = ANALYSIS_TIMEOUT_S, max_pages: int = MAX_PDF_PAGES
    ) -> None:
        """``client``: an ``azure.ai.documentintelligence.DocumentIntelligenceClient`` (or a fake with the same
        call)."""
        self.client = client
        self.timeout_s = timeout_s
        self.max_pages = max_pages

    @classmethod
    def from_settings(cls, s: AzureSettings) -> AzureDocumentIntelligenceParser:
        require_sdk("DOCUMENT_PARSERS=azure_document_intelligence", "azure.ai.documentintelligence")
        from azure.ai.documentintelligence import DocumentIntelligenceClient

        if not s.azure_document_intelligence_endpoint:
            raise ValueError("AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT is not set")
        timeout = int(s.azure_timeout_s)
        client = DocumentIntelligenceClient(
            s.azure_document_intelligence_endpoint,
            credential_for(s.azure_document_intelligence_key),
            connection_timeout=timeout,
            read_timeout=timeout,
            retry_total=RETRIES,
        )
        return cls(client)

    def parse(self, data: bytes, filename: str) -> ParsedDocument:
        from azure.ai.documentintelligence.models import AnalyzeDocumentRequest, DocumentContentFormat
        from azure.core.exceptions import AzureError

        try:
            poller = self.client.begin_analyze_document(
                MODEL_ID,
                AnalyzeDocumentRequest(bytes_source=data),
                output_content_format=DocumentContentFormat.MARKDOWN,
                pages=f"1-{self.max_pages}",  # caps what is analysed and billed
            )
            result = poller.result(timeout=self.timeout_s)
            if not poller.done():  # result() returns whatever it has when the wait runs out
                raise TimeoutError(f"no analysis result after {self.timeout_s:.0f} s")
        except (AzureError, TimeoutError) as exc:
            raise TryNextParser(
                f"{filename}: document analysis is unavailable right now. Try again in a few minutes, "
                "or paste the text.",
                reason=describe(exc),
                transient=True,
            ) from exc
        text = normalise(result.content or "")
        if len(text) < MIN_TEXT_CHARS:
            raise ParseError(f"{filename}: no text found, even with OCR. Paste the text instead.")
        title = next(
            (p.content.strip() for p in (result.paragraphs or []) if p.role == "title" and p.content.strip()),
            None,
        )
        is_pdf = data.startswith(b"%PDF-")
        return ParsedDocument(
            text=text,
            parser=self.name,
            title=title,
            pages=len(result.pages) if is_pdf and result.pages else None,
        )
