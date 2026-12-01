"""Markdown profile documents -> documents + heading-scoped chunks with deterministic ids."""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

NAMESPACE = uuid.UUID("6f1d2b1e-9c43-4c1a-9b7e-0ffe1c0c0a11")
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

    @property
    def embedding_text(self) -> str:
        return f"{self.heading}\n{self.text}" if self.heading else self.text


def load_doc(path: Path, root: Path) -> Doc:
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


def _first_heading(body: str) -> str | None:
    for line in body.splitlines():
        m = _HEADING.match(line)
        if m:
            return m.group(2)
    return None


def chunk_doc(doc: Doc, max_chars: int = MAX_CHARS) -> list[Chunk]:
    """One chunk per section (headings up to level 3 start a new section); long sections are split
    by paragraph. Every chunk keeps its heading path, e.g. ``Projects > Project: Support Copilot``."""
    sections: list[tuple[str, list[str]]] = []
    stack: list[tuple[int, str]] = []
    current: list[str] = []
    heading = ""
    in_code = False

    def flush() -> None:
        text = "\n".join(current).strip()
        if text:
            sections.append((heading, [text]))

    for line in doc.body.splitlines():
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

    chunks: list[Chunk] = []
    for heading, (text,) in sections:
        for piece in _split(text, max_chars):
            ident = uuid.uuid5(NAMESPACE, f"{doc.path}\n{heading}\n{piece}")
            chunks.append(
                Chunk(
                    id=ident,
                    ord=len(chunks),
                    heading=heading,
                    text=piece,
                    content_hash=sha256(heading + "\n" + piece),
                )
            )
    return chunks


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


def load_profile(root: Path) -> list[Doc]:
    return [load_doc(p, root) for p in sorted(root.rglob("*.md"))]
