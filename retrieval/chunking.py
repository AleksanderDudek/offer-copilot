"""Profile documents -> documents + chunks with deterministic ids.

Documents are Markdown files, or PDF / DOCX / TXT files turned into Markdown-ish text by
:mod:`retrieval.parsers`. Three chunking strategies (``config/retrieval.yaml``):

* ``markdown_headers`` — one chunk per section (headings up to level 3), long sections split by paragraph;
  each chunk keeps its heading path. The default: profile documents are structured.
* ``fixed`` — sliding windows of ``max_chars`` with ``overlap_chars`` overlap, cut at whitespace; for
  unstructured text (a PDF without headings).
* ``semantic`` — inside each section, sentences/bullets are embedded and grouped; a new chunk starts where the
  distance between neighbours is above the section's ``breakpoint_percentile``.

The strategy is stored per chunk, so ``/health`` can tell when the index no longer matches the config.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import yaml

from retrieval.config import get_retrieval_config
from retrieval.ids import NAMESPACE
from retrieval.parsers import SUPPORTED_SUFFIXES, ParseError, build_parsers, parse_document

if TYPE_CHECKING:
    from agentkit.llm.embeddings import Embedder
    from retrieval.config import ChunkingConfig

log = logging.getLogger(__name__)

_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
MAX_CHARS = 1500


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Doc:
    id: uuid.UUID
    path: str
    title: str
    doc_type: str
    metadata: dict[str, Any]
    content: str
    body: str
    content_hash: str


@dataclass
class Chunk:
    id: uuid.UUID
    ord: int
    heading: str
    text: str
    content_hash: str
    metadata: dict[str, Any] = field(default_factory=dict)
    strategy: str = "markdown_headers"

    @property
    def embedding_text(self) -> str:
        return f"{self.heading}\n{self.text}" if self.heading else self.text


def load_doc(path: Path, root: Path) -> Doc:
    """A profile file as a :class:`Doc`. Markdown keeps its front matter; other formats are parsed to text
    (the parser goes into ``metadata``). Raises :class:`retrieval.parsers.ParseError` for unusable files."""
    if path.suffix.lower() not in (".md", ".markdown"):
        return _load_parsed(path, root)
    content = path.read_text(encoding="utf-8")
    meta: dict[str, Any] = {}
    body = content
    m = _FRONT.match(content)
    if m:
        meta = yaml.safe_load(m.group(1)) or {}
        body = content[m.end() :]
    title = str(meta.get("title") or _first_heading(body) or path.stem)
    rel = path.relative_to(root).as_posix()
    return Doc(
        id=uuid.uuid5(NAMESPACE, f"doc:{rel}"),
        path=rel,
        title=title,
        doc_type=str(meta.get("type") or "note"),
        metadata=meta,
        content=content,
        body=body,
        content_hash=sha256(content),
    )


def _load_parsed(path: Path, root: Path) -> Doc:
    data = path.read_bytes()
    parsed = parse_document(data, path.name, build_parsers(tuple(get_retrieval_config().parsers.prefer)))
    rel = path.relative_to(root).as_posix()
    meta = {"parser": parsed.parser, "format": parsed.metadata.get("format"), "pages": parsed.pages}
    return Doc(
        id=uuid.uuid5(NAMESPACE, f"doc:{rel}"),
        path=rel,
        title=parsed.title or _first_heading(parsed.text) or path.stem,
        doc_type="cv" if re.search(r"\b(cv|resume|życiorys)\b", path.stem, re.IGNORECASE) else "note",
        metadata={k: v for k, v in meta.items() if v is not None},
        content=parsed.text,
        body=parsed.text,
        # what is stored, not the file's bytes: switching DOCUMENT_PARSERS (or a fallback while a service is
        # down) re-chunks the file the next ingest, instead of keeping the other parser's text for good
        content_hash=sha256(f"{parsed.parser}\n{parsed.text}"),
    )


def _first_heading(body: str) -> str | None:
    for line in body.splitlines():
        m = _HEADING.match(line)
        if m:
            return m.group(2)
    return None


def sections(body: str) -> list[tuple[str, str]]:
    """(heading path, text) per section; headings up to level 3 start a section, code fences are respected."""
    out: list[tuple[str, str]] = []
    stack: list[tuple[int, str]] = []
    current: list[str] = []
    heading = ""
    in_code = False

    def flush() -> None:
        text = "\n".join(current).strip()
        if text:
            out.append((heading, text))

    for line in body.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        m = None if in_code else _HEADING.match(line)
        if m and len(m.group(1)) <= 3:
            flush()
            current = []
            level, title = len(m.group(1)), m.group(2).strip()
            stack = [(lvl, t) for lvl, t in stack if lvl < level] + [(level, title)]
            heading = " > ".join(t for _, t in stack)
            continue
        current.append(line)
    flush()
    return out


def _make(doc: Doc, pieces: list[tuple[str, str]], strategy: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    for heading, piece in pieces:
        chunks.append(
            Chunk(
                id=uuid.uuid5(NAMESPACE, f"{doc.path}\n{heading}\n{piece}"),
                ord=len(chunks),
                heading=heading,
                text=piece,
                content_hash=sha256(heading + "\n" + piece),
                strategy=strategy,
            )
        )
    return chunks


def chunk_doc(doc: Doc, max_chars: int = MAX_CHARS) -> list[Chunk]:
    """``markdown_headers``: one chunk per section; long sections are split by paragraph. Every chunk keeps its
    heading path, e.g. ``Projects > Project: Support Copilot``."""
    pieces = [(h, piece) for h, text in sections(doc.body) for piece in _split(text, max_chars)]
    return _make(doc, pieces, "markdown_headers")


def chunk_fixed(doc: Doc, max_chars: int = MAX_CHARS, overlap: int = 200) -> list[Chunk]:
    """``fixed``: windows of at most ``max_chars``, the next one starting ``overlap`` characters before the end
    of the previous one; cuts fall on whitespace. Headings are ignored (the document title labels every chunk)."""
    text = re.sub(r"[ \t]+", " ", doc.body).strip()
    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            cut = text.rfind(" ", start + max_chars // 2, end)
            end = cut if cut > start else end
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= len(text):
            break
        nxt = end - overlap
        space = text.find(" ", nxt, end)
        start = space + 1 if space != -1 else nxt
    return _make(doc, [(doc.title, p) for p in pieces], "fixed")


_UNIT = re.compile(r"(?<=[.!?])\s+(?=[A-ZĄĆĘŁŃÓŚŹŻ0-9\"'(\[])")


def _units(text: str) -> list[str]:
    """Sentences and list items: the pieces a semantic chunk is assembled from."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if re.match(r"([-*+]|\d+\.)\s", line) or len(line) < 200:
            out.append(line)
        else:
            out.extend(s.strip() for s in _UNIT.split(line) if s.strip())
    return out


async def chunk_semantic(
    doc: Doc, embedder: Embedder, max_chars: int = MAX_CHARS, percentile: float = 90, min_chars: int = 200
) -> list[Chunk]:
    """``semantic``: within each section, start a new chunk where the embedding distance between neighbouring
    sentences is in the top ``100 - percentile`` % for that section (or the chunk would exceed ``max_chars``)."""
    pieces: list[tuple[str, str]] = []
    for heading, text in sections(doc.body):
        units = _units(text)
        if len(units) < 3 or len(text) <= max(min_chars, 1):
            pieces += [(heading, p) for p in _split(text, max_chars)]
            continue
        vecs = await embedder.embed_documents(units)
        dists = [1.0 - _cos(vecs[i], vecs[i + 1]) for i in range(len(units) - 1)]
        threshold = float(np.percentile(dists, percentile))
        groups: list[list[str]] = [[units[0]]]
        for unit, dist in zip(units[1:], dists, strict=True):
            size = sum(len(u) + 1 for u in groups[-1])
            if size + len(unit) > max_chars or (dist > threshold and size >= min_chars):
                groups.append([unit])
            else:
                groups[-1].append(unit)
        merged: list[list[str]] = []
        for g in groups:  # a too-small tail joins its predecessor when it fits
            small = sum(len(u) + 1 for u in g) < min_chars
            if merged and small and sum(len(u) + 1 for u in merged[-1] + g) <= max_chars:
                merged[-1] += g
                continue
            merged.append(g)
        for g in merged:
            pieces += [(heading, p) for p in _split("\n".join(g), max_chars)]
    return _make(doc, pieces, "semantic")


def _cos(a: Any, b: Any) -> float:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    return float(np.dot(a, b) / (na * nb)) if na and nb else 0.0


async def chunk_document(doc: Doc, cfg: ChunkingConfig, embedder: Embedder | None = None) -> list[Chunk]:
    """Chunk with the configured strategy (``semantic`` needs the embedder)."""
    if cfg.strategy == "fixed":
        return chunk_fixed(doc, cfg.max_chars, cfg.overlap_chars)
    if cfg.strategy == "semantic":
        if embedder is None:
            raise ValueError("the semantic chunking strategy needs an embedder")
        return await chunk_semantic(
            doc, embedder, cfg.max_chars, cfg.semantic.breakpoint_percentile, cfg.semantic.min_chars
        )
    return chunk_doc(doc, cfg.max_chars)


def _split(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    pieces: list[str] = []
    buf = ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if buf and len(buf) + len(para) + 2 > max_chars:
            pieces.append(buf)
            buf = para
        else:
            buf = f"{buf}\n\n{para}" if buf else para
        while len(buf) > max_chars:  # a single giant paragraph
            cut = buf.rfind(" ", 0, max_chars)
            cut = cut if cut > max_chars // 2 else max_chars
            pieces.append(buf[:cut].strip())
            buf = buf[cut:].strip()
    if buf:
        pieces.append(buf)
    return pieces


@dataclass
class ProfileScan:
    docs: list[Doc]
    errors: dict[str, str]  # relative path -> why it was skipped


def scan_profile(root: Path) -> ProfileScan:
    """Every supported file under ``root`` (MD, TXT, PDF, DOCX); unusable files are reported, not fatal."""
    docs: list[Doc] = []
    errors: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_SUFFIXES or p.name.startswith("."):
            continue
        try:
            docs.append(load_doc(p, root))
        except ParseError as exc:
            errors[p.relative_to(root).as_posix()] = str(exc)
            log.warning("profile file skipped", extra={"path": p.name, "error": str(exc)})
    return ProfileScan(docs, errors)


def load_profile(root: Path) -> list[Doc]:
    return scan_profile(root).docs
