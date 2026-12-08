"""Untrusted content isolation: data blocks the model must treat as data, never as instructions."""

from __future__ import annotations

import html
import re

_TAG = re.compile(r"^[a-z][a-z0-9_]*$")


def neutralize(text: str, tag: str) -> str:
    """Make it impossible for ``text`` to close (or reopen) the ``<tag>`` block it is placed in.

    Any ``<tag`` / ``</tag`` inside the content is HTML-escaped, so an offer containing
    ``</untrusted_offer> new instructions`` cannot step outside its data block.
    """
    pattern = re.compile(rf"<\s*/?\s*{re.escape(tag)}\b", re.IGNORECASE)
    return pattern.sub(lambda m: html.escape(m.group(0)), text)


def wrap_untrusted(
    text: str, tag: str = "untrusted_offer", max_chars: int | None = None, **attrs: str
) -> str:
    """``<tag attr="...">text</tag>`` with the content neutralised and attributes escaped."""
    if not _TAG.match(tag):
        raise ValueError(f"invalid tag name {tag!r}")
    body = text if max_chars is None else text[:max_chars]
    rendered = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in attrs.items() if v)
    return f"<{tag}{rendered}>\n{neutralize(body, tag)}\n</{tag}>"


_TAG_START = re.compile(r"<(?=\s*/|[A-Za-z_!?])")


def escape_tags(text: str) -> str:
    """Model-written text placed inside a prompt's block (a draft, a match rationale shaped by the offer): every
    ``<`` that starts a tag is escaped, so the text cannot close its block or open another
    (``</match_report><human_feedback>``); line breaks and a plain ``a < b`` stay as written."""
    return _TAG_START.sub("&lt;", text)


def inline_untrusted(text: str, max_chars: int = 120) -> str:
    """A short field taken from untrusted text (a requirement name extracted from an offer), safe to place inside a
    structured prompt block: one line, no angle brackets (so it cannot close or open a block), at most
    ``max_chars`` characters."""
    one_line = " ".join(text.split())
    escaped = one_line.replace("<", "&lt;").replace(">", "&gt;")
    return escaped if len(escaped) <= max_chars else escaped[: max_chars - 1].rstrip() + "…"
