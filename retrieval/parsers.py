"""Document parsers: uploaded files → markdown-ish text that the chunkers and the offer analyst understand.

Built in (no heavy dependencies, ADR 0006): Markdown, plain text, PDF (``pypdf``), DOCX (``python-docx``,
headings and lists become Markdown, tables become pipe tables). Docling and Azure Document Intelligence plug
in behind the same :class:`DocumentParser` protocol as optional extras.

Parsers are tried in preference order (``parsers.prefer``): one that cannot read a file but leaves the door open
raises :class:`TryNextParser` (pypdf on a scan, a document analysis service that is down), and the next parser for
the format gets it. So ``[builtin, azure_document_intelligence]`` sends only scans to Azure, and
``[azure_document_intelligence, builtin]`` keeps the built-ins behind the service.

Files are untrusted: the format is sniffed from the bytes (an extension alone never selects the PDF or DOCX
parser), sizes, page counts and the uncompressed size of DOCX archives are capped, and parse failures surface
as :class:`ParseError` with a message a user can act on.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePath
from typing import Any, Protocol

log = logging.getLogger(__name__)

MAX_BYTES = 15 * 1024 * 1024
MAX_PDF_PAGES = 200
MAX_DOCX_UNCOMPRESSED = 60 * 1024 * 1024
MIN_TEXT_CHARS = 20


class ParseError(ValueError):
    """The file cannot be turned into text; the message is safe to show to the user."""


class TryNextParser(ParseError):
    """This parser cannot read the file, another one may. ``reason`` goes to the log (never a file name, text or a
    service's response); ``transient`` marks a failure worth retrying later, whose message (try again, or paste
    the text) the user then gets when no parser succeeds; ``misconfigured`` marks one that retrying will not fix
    (the service refused the app's credentials), logged as a warning all the same."""

    def __init__(
        self, message: str, *, reason: str, transient: bool = False, misconfigured: bool = False
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.transient = transient
        self.misconfigured = misconfigured


@dataclass
class ParsedDocument:
    text: str
    parser: str
    title: str | None = None
    pages: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class DocumentParser(Protocol):
    name: str
    formats: frozenset[str]  # sniffed formats it handles: markdown, text, pdf, docx

    def parse(self, data: bytes, filename: str) -> ParsedDocument: ...


def sniff(data: bytes, filename: str) -> str:
    """``pdf`` | ``docx`` | ``markdown`` | ``text`` from magic bytes first, extension second."""
    ext = PurePath(filename).suffix.lower()
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" in zf.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            pass
        raise ParseError(f"{filename}: a ZIP archive that is not a Word document (.docx)")
    if b"\x00" in data[:4096]:
        raise ParseError(f"{filename}: binary file in an unsupported format (use PDF, DOCX, MD or TXT)")
    if ext in (".pdf", ".docx", ".doc"):
        raise ParseError(f"{filename}: the content is not a valid {ext[1:].upper()} file")
    return "markdown" if ext in (".md", ".markdown") else "text"


def _decode(data: bytes, filename: str) -> str:
    for enc in ("utf-8-sig", "cp1250", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ParseError(f"{filename}: unknown text encoding")  # pragma: no cover - latin-1 decodes anything


def clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    # line by line: a regex for trailing blanks restarts at every space of a long run (quadratic)
    text = "\n".join(line.rstrip(" \t") for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class MarkdownParser:
    name = "markdown"
    formats = frozenset({"markdown"})

    def parse(self, data: bytes, filename: str) -> ParsedDocument:
        return ParsedDocument(text=clean_text(_decode(data, filename)), parser=self.name)


class TextParser:
    name = "text"
    formats = frozenset({"text"})

    def parse(self, data: bytes, filename: str) -> ParsedDocument:
        return ParsedDocument(text=clean_text(_decode(data, filename)), parser=self.name)


class PdfParser:
    """Text layer of a PDF via ``pypdf``. Scanned PDFs (no text layer) need OCR: docling or Azure."""

    name = "pypdf"
    formats = frozenset({"pdf"})

    def __init__(self, max_pages: int = MAX_PDF_PAGES) -> None:
        self.max_pages = max_pages

    def parse(self, data: bytes, filename: str) -> ParsedDocument:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError

        try:
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                raise ParseError(f"{filename}: the PDF is password-protected; export an unprotected copy")
            pages = reader.pages
            if len(pages) > self.max_pages:
                raise ParseError(f"{filename}: {len(pages)} pages (limit {self.max_pages})")
            texts = [clean_text(p.extract_text() or "") for p in pages]
            title = reader.metadata.title if reader.metadata else None
        except ParseError:
            raise
        except (PdfReadError, ValueError, KeyError, TypeError) as exc:
            raise ParseError(f"{filename}: cannot read the PDF ({type(exc).__name__})") from exc
        text = "\n\n".join(t for t in texts if t)
        if len(text) < MIN_TEXT_CHARS:
            raise TryNextParser(
                f"{filename}: no text layer (a scanned PDF?). Paste the text, or enable OCR (docling / Azure).",
                reason="no text layer",
            )
        return ParsedDocument(
            text=text, parser=self.name, title=str(title) if title else None, pages=len(pages)
        )


class DocxParser:
    """Paragraphs in document order; ``Heading N`` / ``Title`` styles → ``#``, list styles → ``-``, tables → pipes."""

    name = "python-docx"
    formats = frozenset({"docx"})

    def parse(self, data: bytes, filename: str) -> ParsedDocument:
        from docx import Document
        from docx.table import Table

        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if sum(i.file_size for i in zf.infolist()) > MAX_DOCX_UNCOMPRESSED:
                    raise ParseError(f"{filename}: the document expands to more than 60 MB")
            doc = Document(io.BytesIO(data))
        except ParseError:
            raise
        except Exception as exc:  # python-docx raises a mix of KeyError/ValueError/lxml errors
            raise ParseError(f"{filename}: cannot read the Word document ({type(exc).__name__})") from exc
        lines: list[str] = []
        title = doc.core_properties.title or None
        shift = 1 if _has_title(doc) else 0  # a Title paragraph takes '#', headings move down one level
        for block in doc.iter_inner_content():
            if isinstance(block, Table):
                lines.extend(table_markdown([[c.text.strip() for c in r.cells] for r in block.rows]))
                lines.append("")
                continue
            text = block.text.strip()
            if not text:
                continue
            style = (block.style.name if block.style is not None else "") or ""
            if style == "Title":
                lines += [f"# {text}", ""]
                title = title or text
            elif m := re.match(r"Heading (\d)", style):
                lines += [f"{'#' * min(int(m.group(1)) + shift, 6)} {text}", ""]
            elif "List" in style:
                lines.append(f"- {text}")
            else:
                lines += [text, ""]
        text = clean_text("\n".join(lines))
        if len(text) < MIN_TEXT_CHARS:
            raise ParseError(f"{filename}: the document has no text")
        return ParsedDocument(text=text, parser=self.name, title=title)


def _has_title(doc: Any) -> bool:
    return any((p.style is not None and p.style.name == "Title") for p in doc.paragraphs[:5])


def table_markdown(rows: Sequence[Sequence[str]]) -> list[str]:
    rows = [[c.replace("|", "\\|").replace("\n", " ") for c in r] for r in rows if any(c for c in r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [list(r) + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return out


class DoclingParser:
    """Optional (``uv sync --extra docling``): layout-aware PDF/DOCX parsing with OCR for scans."""

    name = "docling"
    formats = frozenset({"pdf", "docx"})

    def __init__(self) -> None:
        try:
            from docling.document_converter import DocumentConverter  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - extra not installed in CI
            raise RuntimeError("docling is not installed: uv sync --extra docling") from exc
        self._converter = DocumentConverter()

    def parse(self, data: bytes, filename: str) -> ParsedDocument:  # pragma: no cover - heavy extra
        from docling.datamodel.base_models import DocumentStream  # type: ignore[import-not-found]

        result = self._converter.convert(DocumentStream(name=filename, stream=io.BytesIO(data)))
        return ParsedDocument(text=clean_text(result.document.export_to_markdown()), parser=self.name)


DEFAULT_PARSERS: tuple[DocumentParser, ...] = (MarkdownParser(), TextParser(), PdfParser(), DocxParser())


@lru_cache(maxsize=4)
def build_parsers(prefer: tuple[str, ...] = ("builtin",)) -> tuple[DocumentParser, ...]:
    """Parsers in preference order (``parsers.prefer``, ``DOCUMENT_PARSERS``); for each format they are tried in
    this order. ``docling`` is skipped with a warning when it is not installed, so the built-ins always remain;
    ``azure_document_intelligence`` without its extra or endpoint raises (the start-up check reports it first)."""
    out: list[DocumentParser] = []
    for name in prefer:
        if name == "builtin":
            out.extend(DEFAULT_PARSERS)
        elif name == "docling":
            try:
                out.append(DoclingParser())
            except RuntimeError as exc:
                log.warning("parser unavailable, skipped", extra={"parser": name, "error": str(exc)})
        elif name == "azure_document_intelligence":
            from retrieval.azure.parser import AzureDocumentIntelligenceParser
            from retrieval.azure.settings import get_azure_settings

            out.append(AzureDocumentIntelligenceParser.from_settings(get_azure_settings()))
        else:
            raise ValueError(f"unknown parser {name!r} (builtin | docling | azure_document_intelligence)")
    if not any(isinstance(p, MarkdownParser) for p in out):
        out.extend(DEFAULT_PARSERS)  # never lose MD/TXT/PDF/DOCX because of a narrow preference list
    return tuple(out)


def parsers_for(fmt: str, parsers: Sequence[DocumentParser] = DEFAULT_PARSERS) -> list[DocumentParser]:
    """The parsers that handle ``fmt``, in preference order."""
    found = [p for p in parsers if fmt in p.formats]
    if not found:
        raise ParseError(f"no parser for {fmt}")
    return found


def parser_for(fmt: str, parsers: Sequence[DocumentParser] = DEFAULT_PARSERS) -> DocumentParser:
    return parsers_for(fmt, parsers)[0]


def parse_document(
    data: bytes,
    filename: str,
    parsers: Sequence[DocumentParser] = DEFAULT_PARSERS,
    max_bytes: int = MAX_BYTES,
) -> ParsedDocument:
    """Sniff, then try the parsers for the format in order until one reads it. Raises :class:`ParseError`: the
    first transient failure's (try again later) when every parser passed, else the last parser's."""
    if len(data) > max_bytes:
        raise ParseError(f"{filename}: {len(data) // 1024} KB (limit {max_bytes // 1024 // 1024} MB)")
    if not data.strip():
        raise ParseError(f"{filename}: the file is empty")
    fmt = sniff(data, filename)
    passed: list[TryNextParser] = []
    for parser in parsers_for(fmt, parsers):
        try:
            parsed = parser.parse(data, filename)
        except TryNextParser as exc:
            # the format and the reason only: the file name and its text are personal data
            log.log(
                logging.WARNING if exc.transient or exc.misconfigured else logging.INFO,
                "parser passed the file on",
                extra={"parser": parser.name, "format": fmt, "reason": exc.reason},
            )
            passed.append(exc)
            continue
        parsed.metadata.setdefault("format", fmt)
        if any(e.transient for e in passed):  # a preferred parser was down: worth reading again later
            parsed.metadata["after_transient_failure"] = True
        return parsed
    raise next((e for e in passed if e.transient), passed[-1])


SUPPORTED_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".pdf", ".docx"})
