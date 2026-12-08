"""Reversible pseudonymisation of contact data before calls to external model providers (ADR 0007).

Emails, phone numbers, PESEL, IBAN / Polish account numbers and profile links (LinkedIn, GitHub, GitLab, X) are
replaced with stable placeholders (``[EMAIL_1]``) in everything sent to a provider outside
``pii.skip_providers`` and restored in what comes back (``agentkit.context.redaction`` applies it).

Whose data is it? Values first seen inside an ``<untrusted_offer>`` block belong to someone else (a recruiter);
their placeholders are restored only for analysis tasks (``pii.restore_foreign_for``) and are replaced with
``[contact removed]`` in anything written for the candidate — the CV and the message never carry a recruiter's
contact data back from the model.

Regexes are conservative: a phone number needs a ``+`` prefix, separators in the usual groupings, or exactly
nine digits, so salary ranges ("25000-30000") and dates stay readable for the model. PESEL and IBAN are checked
with their checksums.

With ``engine: presidio`` person names found by Presidio's NER are pseudonymised too (``[PERSON_1]``). A name is
not contact data, so name placeholders are always restored — "Dear Ms Nowak" survives into the message.
"""

from __future__ import annotations

import contextlib
import importlib
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from agentkit.context import active_redactor, redaction_scope
from app.guardrails.config import PiiConfig, PiiKind, PresidioConfig, get_guardrails_config
from app.models.schemas import GuardrailEvent

_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
_PROFILE = re.compile(
    r"(?<![\w/])(?:https?://)?(?:www\.)?(?:linkedin\.com/in|github\.com|gitlab\.com|x\.com|twitter\.com)"
    r"/[A-Za-z0-9_.%-]+(?:/[A-Za-z0-9_.%-]+)*/?",
    re.IGNORECASE,
)
_PHONE = re.compile(
    r"(?<![\w+])(?:"
    r"\+\d{1,3}[ .-]?\(?\d{2,3}\)?(?:[ .-]?\d{2,4}){2,4}"  # +48 600 700 800, +44 20 7946 0958
    r"|\d{3}[ .-]\d{3}[ .-]\d{3}"  # 600-700-800
    r"|\(?\d{2}\)?[ .-]\d{3}[ .-]\d{2}[ .-]\d{2}"  # (22) 123 45 67
    r"|\d{9}"  # 600700800
    r")(?![\w])"
)
_PESEL = re.compile(r"(?<!\d)\d{11}(?!\d)")
_IBAN = re.compile(r"(?<![A-Z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Z0-9])")
_NRB = re.compile(r"(?<!\d)\d{2}(?: ?\d{4}){6}(?!\d)")  # Polish account number without the country code
_UNTRUSTED = re.compile(r"<untrusted_offer\b[^>]*>.*?</untrusted_offer>", re.DOTALL | re.IGNORECASE)
_PLACEHOLDER = re.compile(r"\[(EMAIL|PHONE|PESEL|IBAN|PROFILE_URL|PERSON)_\d+\]")

REMOVED = "[contact removed]"

NameFinder = Callable[[str], list[tuple[int, int]]]
"""(start, end) spans of person names in a text."""


def _pesel_ok(v: str) -> bool:
    d = [int(c) for c in v]
    return (10 - sum(w * x for w, x in zip((1, 3, 7, 9, 1, 3, 7, 9, 1, 3), d, strict=False)) % 10) % 10 == d[
        10
    ]


def _iban_ok(v: str) -> bool:
    s = v.replace(" ", "").upper()
    if len(s) < 15 or len(s) > 34:
        return False
    moved = s[4:] + s[:4]
    digits = "".join(str(int(c, 36)) for c in moved)
    return int(digits) % 97 == 1


def _nrb_ok(v: str) -> bool:
    return _iban_ok("PL" + v.replace(" ", ""))


@dataclass(frozen=True)
class _Finder:
    kind: PiiKind
    pattern: re.Pattern[str]
    valid: Callable[[str], bool] = lambda _v: True


# Order matters: checksummed identifiers first, so their digits are gone before the phone pattern runs.
FINDERS: tuple[_Finder, ...] = (
    _Finder("email", _EMAIL),
    _Finder("profile_url", _PROFILE),
    _Finder("pesel", _PESEL, _pesel_ok),
    _Finder("iban", _IBAN, _iban_ok),
    _Finder("iban", _NRB, _nrb_ok),
    _Finder("phone", _PHONE),
)


def normalize(kind: str, value: str) -> str:
    if kind == "email":
        return value.casefold()
    if kind == "person":
        return " ".join(value.casefold().split())
    if kind in ("phone", "pesel"):
        return re.sub(r"\D", "", value)[-9:] if kind == "phone" else value
    if kind == "iban":
        return value.replace(" ", "").upper()
    return re.sub(r"^(https?://)?(www\.)?", "", value.casefold()).rstrip("/")


def find_contacts(text: str, kinds: Iterable[PiiKind] | None = None) -> list[tuple[PiiKind, str]]:
    """(kind, matched text) for every contact detail in ``text``, in finder order."""
    wanted = set(kinds) if kinds is not None else None
    out: list[tuple[PiiKind, str]] = []
    for f in FINDERS:
        if wanted is not None and f.kind not in wanted:
            continue
        for m in f.pattern.finditer(text):
            if f.valid(m.group(0)):
                out.append((f.kind, m.group(0)))
                text = text.replace(m.group(0), " " * len(m.group(0)))
    return out


@lru_cache(maxsize=2)
def presidio_names(cfg: PresidioConfig) -> NameFinder:
    """Presidio ``AnalyzerEngine`` over one spaCy model, built once; fails loudly when it is not installed."""
    try:
        analyzer_mod: Any = importlib.import_module("presidio_analyzer")
        nlp_mod: Any = importlib.import_module("presidio_analyzer.nlp_engine")
    except ImportError as exc:
        raise RuntimeError(
            "guardrails pii.engine is 'presidio' but presidio-analyzer is not installed: "
            f"uv pip install presidio-analyzer && uv run python -m spacy download {cfg.model}"
        ) from exc
    provider = nlp_mod.NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": cfg.language, "model_name": cfg.model}],
        }
    )
    analyzer = analyzer_mod.AnalyzerEngine(
        nlp_engine=provider.create_engine(), supported_languages=[cfg.language]
    )

    def find(text: str) -> list[tuple[int, int]]:
        results = analyzer.analyze(text=text, language=cfg.language, entities=["PERSON"])
        return [(int(r.start), int(r.end)) for r in results if float(r.score) >= cfg.min_score]

    return find


class Pseudonymizer:
    """One per node call: placeholders are stable within it; outputs are restored before state is written."""

    def __init__(
        self, cfg: PiiConfig, names: NameFinder | None = None, foreign_sources: Sequence[str] = ()
    ) -> None:
        """``foreign_sources``: texts whose contact details belong to someone else wherever they show up later —
        the offer the run analyses. A recruiter's email copied into an extracted field or a match note is still
        the recruiter's, outside any ``<untrusted_offer>`` block."""
        self.kinds = set(cfg.kinds)
        self._known_foreign = {(k, normalize(k, v)) for src in foreign_sources for k, v in find_contacts(src)}
        if names is None and cfg.engine == "presidio":
            names = presidio_names(cfg.presidio)
        self.names = names
        self.restore_foreign_for = set(cfg.restore_foreign_for)
        self._placeholder_of: dict[tuple[str, str], str] = {}
        self._value_of: dict[str, str] = {}
        self._own: set[str] = set()
        self._foreign: set[str] = set()
        self._numbers: Counter[str] = Counter()
        self.redacted: Counter[str] = Counter()
        self._suppressed: set[str] = set()  # placeholders: a streamed and a final restore count once

    def add_foreign_sources(self, sources: Sequence[str]) -> None:
        """More texts whose contact details are someone else's (a nested ``pii_scope`` joining this one)."""
        self._known_foreign |= {(k, normalize(k, v)) for src in sources for k, v in find_contacts(src)}

    # -- redact --------------------------------------------------------------------------------

    def redact(self, text: str) -> str:
        out: list[str] = []
        pos = 0
        for m in _UNTRUSTED.finditer(text):
            out.append(self._sub(text[pos : m.start()], foreign=False))
            out.append(self._sub(m.group(0), foreign=True))
            pos = m.end()
        out.append(self._sub(text[pos:], foreign=False))
        return "".join(out)

    def _sub(self, text: str, *, foreign: bool) -> str:
        for f in FINDERS:
            if f.kind not in self.kinds:
                continue

            def repl(m: re.Match[str], f: _Finder = f) -> str:
                value = m.group(0)
                return self._placeholder(f.kind, value, foreign) if f.valid(value) else value

            text = f.pattern.sub(repl, text)
        if self.names is not None:
            limit = len(text)
            for start, end in sorted(self.names(text), reverse=True):  # right to left: offsets stay valid
                name = text[start:end]
                if end > limit or not name.strip() or _PLACEHOLDER.search(name):
                    continue  # overlaps a span already replaced, or covers a placeholder
                text = text[:start] + self._placeholder("person", name, foreign) + text[end:]
                limit = start
        return text

    def _placeholder(self, kind: str, value: str, foreign: bool) -> str:
        key = (kind, normalize(kind, value))
        foreign = foreign or key in self._known_foreign
        ph = self._placeholder_of.get(key)
        if ph is None:
            self._numbers[kind] += 1
            ph = f"[{kind.upper()}_{self._numbers[kind]}]"
            self._placeholder_of[key] = ph
            self._value_of[ph] = value
        (self._foreign if foreign else self._own).add(ph)
        self.redacted[kind] += 1
        return ph

    # -- restore -------------------------------------------------------------------------------

    def restore(self, text: str, task: str) -> str:
        def repl(m: re.Match[str]) -> str:
            ph = m.group(0)
            value = self._value_of.get(ph)
            if value is None:
                return ph  # not ours (the model invented it, or it came from elsewhere): leave as is
            foreign_only = ph in self._foreign and ph not in self._own
            if foreign_only and task not in self.restore_foreign_for and not ph.startswith("[PERSON_"):
                self._suppressed.add(ph)
                return REMOVED
            return value

        return _PLACEHOLDER.sub(repl, text)

    # -- reporting -----------------------------------------------------------------------------

    @property
    def suppressed(self) -> int:
        """Distinct contact details of other people kept out of model output."""
        return len(self._suppressed)

    def events(self, node: str) -> list[GuardrailEvent]:
        out: list[GuardrailEvent] = []
        total = sum(self.redacted.values())
        if total:
            kinds = ", ".join(f"{k}×{n}" for k, n in sorted(self.redacted.items()))
            out.append(
                GuardrailEvent(
                    kind="pii",
                    action="redacted",
                    node=node,
                    count=total,
                    rules=sorted(self.redacted),
                    detail=f"Personal data replaced with placeholders before external model calls ({kinds}).",
                )
            )
        if self.suppressed:
            out.append(
                GuardrailEvent(
                    kind="pii",
                    action="removed",
                    node=node,
                    count=self.suppressed,
                    detail="Contact details of other people (from the offer) removed from model output.",
                )
            )
        return out


def mask(kind: str, value: str) -> str:
    """A recognisable but not reusable form of a contact detail, for messages shown to people."""
    if kind == "email" and "@" in value:
        user, _, domain = value.partition("@")
        return f"{user[:1]}***@{domain}"
    if kind in ("phone", "pesel", "iban"):
        digits = re.sub(r"\s", "", value)
        return "***" + digits[-3:]
    return normalize(kind, value).split("/")[0] + "/***"


def foreign_contacts(texts: Sequence[str], own_sources: Sequence[str]) -> list[tuple[PiiKind, str]]:
    """Contact details in ``texts`` (a draft) that appear in none of ``own_sources`` (the candidate's profile)."""
    own = {(k, normalize(k, v)) for src in own_sources for k, v in find_contacts(src)}
    seen: set[tuple[str, str]] = set()
    out: list[tuple[PiiKind, str]] = []
    for text in texts:
        for k, v in find_contacts(text):
            key = (k, normalize(k, v))
            if key not in own and key not in seen:
                seen.add(key)
                out.append((k, v))
    return out


@contextlib.contextmanager
def pii_scope(foreign_sources: Sequence[str] = ()) -> Iterator[Pseudonymizer | None]:
    """Pseudonymise personal data in every model call made inside the block, for providers not in
    ``pii.skip_providers`` (config/guardrails.yaml, ADR 0007), and restore it in their answers.

    Graph nodes get this from ``traced``; code that calls a model outside a run (the knowledge-graph build, the
    evaluation judge) opens it around each call, so a placeholder never outlives the call that restores it.
    ``foreign_sources``: texts whose contact details belong to someone else (the offer). Yields the pseudonymiser,
    or ``None`` when ``pii.enabled`` is off.

    Inside another scope (a helper called from a graph node) it joins that scope instead of replacing it: the node's
    pseudonymiser already knows the offer's contacts as someone else's and reports what it redacted with the node's
    guardrail events; ``foreign_sources`` are added to it."""
    pii = get_guardrails_config().pii
    if not pii.enabled:
        yield None
        return
    outer = active_redactor()
    if isinstance(outer, Pseudonymizer):
        outer.add_foreign_sources(foreign_sources)
        yield outer
        return
    pseudo = Pseudonymizer(pii, foreign_sources=foreign_sources)
    with redaction_scope(pseudo, pii.skip_providers):
        yield pseudo
