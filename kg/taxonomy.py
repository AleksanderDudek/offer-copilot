"""Skill taxonomy: aliases -> canonical names, plus a parent hierarchy for transferable skills."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

_NORM = re.compile(r"[\s_]+")


def norm(name: str) -> str:
    """Casefold and collapse whitespace: 'Lang  Chain' -> 'lang chain'."""
    return _NORM.sub(" ", name.strip().casefold())


@dataclass(frozen=True)
class TaxonomyEntry:
    canonical: str
    aliases: tuple[str, ...] = ()
    parent: str | None = None
    exact_case: bool = False


@dataclass
class Taxonomy:
    entries: dict[str, TaxonomyEntry] = field(default_factory=dict)  # norm(canonical) -> entry
    alias_map: dict[str, str] = field(default_factory=dict)  # norm(alias) -> canonical

    @classmethod
    def from_entries(cls, entries: Iterable[TaxonomyEntry]) -> Taxonomy:
        tax = cls()
        for e in entries:
            tax.entries[norm(e.canonical)] = e
            tax.alias_map[norm(e.canonical)] = e.canonical
            for a in e.aliases:
                tax.alias_map.setdefault(norm(a), e.canonical)
        return tax

    @classmethod
    def from_rows(cls, rows: Iterable[tuple[str, str, str | None]]) -> Taxonomy:
        """Build from ``skill_taxonomy`` rows (alias, canonical, parent)."""
        parents: dict[str, str | None] = {}
        aliases: dict[str, list[str]] = {}
        for alias, canonical, parent in rows:
            parents.setdefault(canonical, parent)
            if parent and not parents.get(canonical):
                parents[canonical] = parent
            aliases.setdefault(canonical, []).append(alias)
        return cls.from_entries(
            TaxonomyEntry(canonical=c, aliases=tuple(a), parent=parents.get(c)) for c, a in aliases.items()
        )

    def canonical(self, name: str) -> str | None:
        return self.alias_map.get(norm(name))

    _GENERIC = re.compile(
        r"\b(design|practices?|experience|knowledge|development|skills?|frameworks?|concepts|fundamentals|basics|"
        r"in production|hands-on|commercial|programming|language|platform|tools?|ecosystem)\b",
        re.IGNORECASE,
    )

    def resolve_name(self, name: str) -> str | None:
        """Lenient lookup for names written by people or models: exact alias, then without a parenthetical
        ("Model Context Protocol (MCP)"), then the parenthetical itself, then without generic words
        ("LLM evaluation practices"), then the first taxonomy skill mentioned in the name."""
        if c := self.canonical(name):
            return c
        inner = re.findall(r"\(([^)]*)\)", name)
        outer = re.sub(r"\s*\([^)]*\)", "", name).strip()
        for cand in (outer, *inner, self._GENERIC.sub(" ", outer)):
            if cand.strip() and (c := self.canonical(cand)):
                return c
        found = self.find_mentions(name)
        return found[0] if found else None

    def entry(self, name: str) -> TaxonomyEntry | None:
        c = self.canonical(name)
        return self.entries.get(norm(c)) if c else None

    def parent(self, name: str) -> str | None:
        e = self.entry(name)
        return e.parent if e else None

    def children(self, name: str) -> list[str]:
        c = self.canonical(name)
        if not c:
            return []
        return [e.canonical for e in self.entries.values() if e.parent and norm(e.parent) == norm(c)]

    def ancestors(self, name: str) -> list[str]:
        out: list[str] = []
        cur = self.parent(name)
        while cur and cur not in out:
            out.append(cur)
            cur = self.parent(cur)
        return out

    def related(self, name: str) -> list[tuple[str, str, float]]:
        """(skill, relation, weight) for transfer: parent/children strong, siblings weak."""
        c = self.canonical(name)
        if not c:
            return []
        out: list[tuple[str, str, float]] = []
        parent = self.parent(c)
        if parent:
            out.append((parent, "SUBSKILL_OF", 0.8))
            for sib in self.children(parent):
                if norm(sib) != norm(c):
                    out.append((sib, "RELATED_TO", 0.5))
        for child in self.children(c):
            out.append((child, "SUBSKILL_OF", 0.8))
        return out

    def rows(self) -> list[tuple[str, str, str | None]]:
        """(alias, canonical, parent) rows for the ``skill_taxonomy`` table (aliases lower-cased)."""
        out: dict[str, tuple[str, str, str | None]] = {}
        for e in self.entries.values():
            for a in (e.canonical, *e.aliases):
                out.setdefault(norm(a), (norm(a), e.canonical, e.parent))
        return list(out.values())

    # ---- mention detection -------------------------------------------------------------------

    def _patterns(self) -> tuple[re.Pattern[str] | None, re.Pattern[str] | None, dict[str, str]]:
        cached = getattr(self, "_compiled", None)
        if cached is not None:
            return cached  # type: ignore[no-any-return]
        ci: list[str] = []
        cs: list[str] = []
        exact: dict[str, str] = {}
        for e in self.entries.values():
            for a in (e.canonical, *e.aliases):
                if e.exact_case:
                    cs.append(a)
                    exact[a] = e.canonical
                else:
                    ci.append(a)

        def build(terms: list[str], flags: int) -> re.Pattern[str] | None:
            if not terms:
                return None
            alt = "|".join(re.escape(t) for t in sorted(set(terms), key=len, reverse=True))
            return re.compile(rf"(?<![\w/.+#-])(?:{alt})(?![\w/+#]|\.\w)", flags)

        compiled = (build(ci, re.IGNORECASE), build(cs, 0), exact)
        object.__setattr__(self, "_compiled", compiled)
        return compiled

    def find_mentions(self, text: str) -> list[str]:
        """Canonical skills mentioned in ``text``, in order of first appearance, de-duplicated."""
        ci, cs, exact = self._patterns()
        found: list[tuple[int, str]] = []
        if ci:
            found += [(m.start(), self.alias_map[norm(m.group(0))]) for m in ci.finditer(text)]
        if cs:
            found += [(m.start(), exact[m.group(0)]) for m in cs.finditer(text)]
        out: list[str] = []
        for _, c in sorted(found):
            if c not in out:
                out.append(c)
        return out


@lru_cache(maxsize=4)
def load_taxonomy(path: Path) -> Taxonomy:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entries = []
    for canonical, spec in (raw.get("skills") or {}).items():
        spec = spec or {}
        entries.append(
            TaxonomyEntry(
                canonical=str(canonical),
                aliases=tuple(str(a) for a in spec.get("aliases") or ()),
                parent=spec.get("parent"),
                exact_case=bool(spec.get("exact_case", False)),
            )
        )
    return Taxonomy.from_entries(entries)
