"""specs/013: the security and governance documents are complete and say only what the code does. Every reference
in them resolves (tests/unit/doc_refs.py); the OWASP map covers the ten 2025 risks and the §12 guardrails; the risk
register has every field for every risk; the retention statement lists every table and store and every audited
action; the AI Act assessment is dated and sourced."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest

from app.config import ROOT
from tests.unit.doc_refs import audit_writes, malformed, refs, tables, unresolved

OWASP = ROOT / "docs" / "security" / "owasp-llm.md"
GOVERNANCE = ROOT / "docs" / "governance"
REGISTER = GOVERNANCE / "risk-register.md"
RETENTION = GOVERNANCE / "data-retention.md"
AI_ACT = GOVERNANCE / "ai-act-assessment.md"
MODEL_CARD = GOVERNANCE / "model-card.md"
AZURE_GUIDE = ROOT / "docs" / "azure.md"
AZURE_ADR = ROOT / "docs" / "adr" / "0019-azure-adapters.md"
DOCS = [OWASP, REGISTER, RETENTION, AI_ACT, MODEL_CARD, AZURE_GUIDE, AZURE_ADR]

OWASP_2025 = [
    "LLM01: Prompt Injection",
    "LLM02: Sensitive Information Disclosure",
    "LLM03: Supply Chain",
    "LLM04: Data and Model Poisoning",
    "LLM05: Improper Output Handling",
    "LLM06: Excessive Agency",
    "LLM07: System Prompt Leakage",
    "LLM08: Vector and Embedding Weaknesses",
    "LLM09: Misinformation",
    "LLM10: Unbounded Consumption",
]
OWASP_PARTS = ["How it shows up here", "Mechanisms", "Tests", "Residual risk"]
# docs/spec.md §12: each guardrail is cited by the code that implements it
GUARDRAILS = {
    "input size limit": ("config", "config/guardrails.yaml#input.max_offer_chars"),
    "offer domain allowlist": ("code", "mcp_servers/offers/service.py::domain_allowed"),
    "injection heuristics": ("code", "app/guardrails/injection.py::scan"),
    "guardrail_check task": ("code", "app/guardrails/injection.py::screen_offer"),
    "data-block marker neutralisation": ("code", "agentkit/context/isolation.py::neutralize"),
    "PII pseudonymisation": ("code", "app/guardrails/pii.py::Pseudonymizer"),
    "reviewer grounding check": ("code", "app/graph/nodes/reviewer.py::deterministic_review"),
    "other people's contact data blocked": ("code", "app/graph/nodes/reviewer.py::contact_check"),
    "schema validation of model output": ("code", "agentkit/llm/structured.py"),
    "guardrail_triggered event": ("code", "app/guardrails/__init__.py::record_events"),
}
REQUIRED_RISKS = {f"R{n}" for n in range(1, 13)}
LEVELS = {"low", "medium", "high"}
RISK_ID = re.compile(r"\bR(\d+)\b")
NON_TABLE_STORES = [
    "Upload folder",
    "Profile folder",
    "MCP caches",
    "Embedding cache",
    "Rate-limit counters",
    "Traces",
    "Logs",
    "Browser",
    "Private evaluation folders",
    # the Azure adapters (specs/015): only used when switched on, listed whatever the deployment
    "Blob container",
    "Search index",
    "Document Intelligence",
]
AI_ACT_SECTIONS = [
    "Roles",
    "Classification",
    "What would change the classification",
    "Transparency",
    "Other obligations",
    "Sources",
]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def sections(text: str, level: str) -> dict[str, str]:
    """Heading text -> body, for headings of exactly ``level`` (``##`` or ``###``)."""
    parts = re.split(rf"^{level} (.+)$", text, flags=re.M)
    return {parts[i].strip(): parts[i + 1] for i in range(1, len(parts), 2)}


def body_rows(text: str) -> list[list[str]]:
    """The body rows of each Markdown table in ``text`` (header and separator dropped), cells stripped."""
    out: list[list[str]] = []
    for block in re.split(r"\n(?!\|)", text):
        lines = [line for line in block.splitlines() if line.startswith("|")]
        if len(lines) > 2:
            out += [[c.strip() for c in line.strip().strip("|").split(" | ")] for line in lines[2:]]
    return out


def register() -> dict[str, tuple[str, str]]:
    """Risk id -> (title, body) from the register's ``### R<n>: <title>`` sections."""
    out: dict[str, tuple[str, str]] = {}
    for heading, body in sections(read(REGISTER), "###").items():
        rid, _, title = heading.partition(": ")
        assert re.fullmatch(r"R\d+", rid), f"risk heading {heading!r} is not 'R<n>: <title>'"
        out[rid] = (title, body)
    return out


# -- every document ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.name)
def test_every_reference_holds(path: Path) -> None:
    assert path.is_file(), f"{path.relative_to(ROOT)} is missing"
    text = read(path)
    assert refs(text), f"{path.name} cites nothing the test can check"
    bad = malformed(text)
    assert not bad, f"{path.name} has inline code that looks like a reference but is not one: {bad}"
    broken = unresolved(text)
    assert not broken, f"{path.name} has references that do not hold:\n" + "\n".join(broken)


@pytest.mark.parametrize("path", [OWASP, RETENTION, MODEL_CARD, AI_ACT], ids=lambda p: p.name)
def test_every_risk_id_cited_is_in_the_register(path: Path) -> None:
    known = set(register())
    cited = {f"R{n}" for n in RISK_ID.findall(read(path))}
    assert cited <= known, f"{path.name} cites risks the register does not have: {sorted(cited - known)}"


# -- OWASP map (AC1) ---------------------------------------------------------------------------------------------


def test_the_owasp_map_has_the_ten_2025_risks_in_order() -> None:
    assert [h for h in sections(read(OWASP), "##") if h.startswith("LLM")] == OWASP_2025


@pytest.mark.parametrize("risk", OWASP_2025)
def test_each_owasp_risk_has_mechanisms_tests_and_residual(risk: str) -> None:
    parts = sections(sections(read(OWASP), "##")[risk], "###")
    assert list(parts) == OWASP_PARTS, f"{risk}: subsections {list(parts)}"
    assert parts["How it shows up here"].strip(), f"{risk}: say how it shows up here"
    kinds = {k for k, _ in refs(parts["Mechanisms"])}
    assert kinds & {"code", "config"}, f"{risk}: a mechanism needs a code: or config: reference"
    assert [v for k, v in refs(parts["Tests"]) if k == "test"], f"{risk}: name the tests that prove it"
    assert re.search(r"^- \S", parts["Residual risk"], re.M), f"{risk}: state the residual risk"


def test_the_owasp_map_cites_every_section_12_guardrail() -> None:
    cited = set(refs(read(OWASP)))
    missing = [name for name, ref in GUARDRAILS.items() if ref not in cited]
    assert not missing, f"the OWASP map does not cite: {missing}"


# -- risk register (AC2) -----------------------------------------------------------------------------------------


def test_the_register_has_the_required_risks_numbered_in_order() -> None:
    ids = list(register())
    assert set(ids) >= REQUIRED_RISKS, f"missing risks: {sorted(REQUIRED_RISKS - set(ids))}"
    assert ids == [f"R{n}" for n in range(1, len(ids) + 1)], ids


@pytest.mark.parametrize("rid", list(register()) if REGISTER.is_file() else sorted(REQUIRED_RISKS))
def test_each_risk_is_complete(rid: str) -> None:
    title, body = register()[rid]
    assert title.strip()
    fields = dict(re.findall(r"^\*\*(\w+):\*\*[ \t]*(.*)$", body, re.M))
    assert fields.get("Likelihood") in LEVELS and fields.get("Impact") in LEVELS, f"{rid}: levels {fields}"
    assert fields.get("Owner"), f"{rid}: no owner"
    mitigations = body.split("**Mitigations:**", 1)[1].split("**Tests:**")[0].split("**Residual:**")[0]
    assert {k for k, _ in refs(mitigations)} & {"code", "config", "setting"}, (
        f"{rid}: mitigations need a reference"
    )
    tests = body.split("**Tests:**", 1)[1].split("**Residual:**")[0] if "**Tests:**" in body else ""
    assert [k for k, _ in refs(tests) if k == "test"] or fields.get("Residual"), (
        f"{rid}: a test or a residual"
    )


# -- data retention and the audit catalogue (AC5, AC7) -----------------------------------------------------------


def stores() -> list[list[str]]:
    rows = body_rows(sections(read(RETENTION), "##")["Stores"])
    assert rows and all(len(r) == 5 for r in rows), "Stores: Store | Holds | Kept for | Deleted by | Proof"
    return rows


def test_every_table_has_a_retention_row_and_no_row_names_a_missing_table() -> None:
    listed = [v for k, v in refs("\n".join(r[0] for r in stores())) if k == "table"]
    assert len(listed) == len(set(listed)), "a table is listed twice"
    assert set(listed) == set(tables()), (
        f"not listed: {sorted(set(tables()) - set(listed))}; unknown: {sorted(set(listed) - set(tables()))}"
    )


# "Kept for" is a setting, the code that fixes the period, or one of these forms
KEPT_FORMS = (
    "With its ",
    "With their ",
    "As ",
    "Until ",
    "For the life of the database",
    "Decided outside the system",
)
FIXED_PERIOD = re.compile(r"\b(\d[\d ]*|an?|one)\s+(second|minute|hour|day|week|month|year)s?\b", re.I)


def test_every_store_says_how_it_is_deleted_and_proves_it() -> None:
    known = set(register())
    for store, holds, kept, deleted, proof in stores():
        assert holds and kept and deleted, f"{store}: holds / kept for / deleted by"
        proved = [v for k, v in refs(proof) if k == "test"]
        no_path = re.fullmatch(r"no deletion path \((R\d+)\)", proof)
        assert proved or proof == "no personal data" or no_path, f"{store}: proof is {proof!r}"
        if no_path:
            assert no_path.group(1) in known
        cited = [k for k, _ in refs(kept) if k in ("setting", "code")]
        assert cited or kept.startswith(KEPT_FORMS), f"{store}: kept for {kept!r} is not a form the page uses"
        if FIXED_PERIOD.search(kept):
            assert cited, f"{store}: {kept!r} names a fixed period: cite the code or setting that sets it"


def test_the_non_table_stores_and_the_defaults_are_listed() -> None:
    labels = [r[0] for r in stores()]
    missing = [s for s in NON_TABLE_STORES if not any(label.startswith(s) for label in labels)]
    assert not missing, f"stores not listed: {missing}"
    settings = sections(read(RETENTION), "##")["Settings"]
    for name in ("RETENTION_DAYS", "AUDIT_RETENTION_DAYS", "RETENTION_SWEEP_HOURS"):
        assert f"`setting: {name}`" in settings
    assert settings.count("0 (kept until deleted)") == 2


def test_the_audit_catalogue_matches_what_the_code_writes() -> None:
    actions, unreadable = audit_writes()
    assert not unreadable, f"AuditEntry calls with an action that is not a literal: {unreadable}"
    audit = sections(read(RETENTION), "##")["Audit log"]
    rows = body_rows(audit)
    catalogued = {v: row for row in rows for k, v in refs(row[0]) if k == "audit"}
    assert set(catalogued) == set(actions), (
        f"not catalogued: {sorted(set(actions) - set(catalogued))}; "
        f"no longer written: {sorted(set(catalogued) - set(actions))}"
    )
    for action, (_, writer, proof) in catalogued.items():
        assert any(k == "code" for k, _ in refs(writer)), f"{action}: name the code that writes it"
        assert any(k == "test" for k, _ in refs(proof)), f"{action}: name the test that proves the row"
    not_audited = sections(audit, "###")["Not audited"]
    bullets = re.findall(r"^- .+(?:\n  .+)*", not_audited, re.M)
    assert bullets and all(RISK_ID.search(b) for b in bullets), "each write that is not audited has a risk id"


# -- AI Act assessment (AC4) -------------------------------------------------------------------------------------


def test_the_ai_act_assessment_is_dated_and_sourced() -> None:
    text = read(AI_ACT)
    date = re.search(r"^\*\*Verified on:\*\* (\d{4}-\d{2}-\d{2})$", text, re.M)
    assert date, "no '**Verified on:** YYYY-MM-DD' line"
    assert dt.date.fromisoformat(date.group(1)) <= dt.date.today()
    found = list(sections(text, "##"))
    assert [s for s in found if s in AI_ACT_SECTIONS] == AI_ACT_SECTIONS, found
    sources = re.findall(r"^- .+$", sections(text, "##")["Sources"], re.M)
    assert sources and all(re.search(r"\[[^\]]+\]\(https://[^)]+\)", s) for s in sources), (
        "every source a link"
    )
    assert any("eur-lex.europa.eu" in s for s in sources)
