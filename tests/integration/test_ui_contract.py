"""The web UI's hand-written response types (``web/src/lib/types.ts``) against the real API (specs/011 AC10).

The endpoints that answer a plain JSON object have an open OpenAPI schema, so ``pnpm gen:api`` cannot type their
responses; ``types.ts`` does it by hand. This test reads the interfaces from that file and drives a run on the fake
provider through every endpoint the UI reads: a field the UI declares as always there (no ``?``) must be in the
response, so a rename on either side fails here instead of as a blank cell on a page.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from agentkit.llm.fake import FakeChatModel
from app.config import ROOT
from kg.build import build_graph
from retrieval.ingest import ingest_profile
from tests.api_harness import api_settings, parse_sse, serve, wait_for
from tests.graph_fakes import Script

TYPES = ROOT / "web" / "src" / "lib" / "types.ts"
OFFER = (
    "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. "
    "B2B, remote, salary 25-30k PLN. We offer interesting work. "
) * 6


def interfaces(source: str) -> dict[str, dict[str, bool]]:
    """``export interface`` name → its own fields (not those of inline nested types) → required (no ``?``)."""
    found: dict[str, dict[str, bool]] = {}
    current: dict[str, bool] | None = None
    depth = 0
    for line in source.splitlines():
        if current is None:
            start = re.match(r"export interface (\w+)\s*\{", line)
            if start:
                current = found.setdefault(start.group(1), {})
                depth = 1
            continue
        field = re.match(r"\s+(\w+)(\?)?:", line)
        if depth == 1 and field:
            current[field.group(1)] = field.group(2) is None
        depth += line.count("{") - line.count("}")
        if depth == 0:
            current = None
    return found


SHAPES = interfaces(TYPES.read_text(encoding="utf-8"))


def conforms(value: Any, name: str) -> None:
    assert isinstance(value, dict), f"{name}: expected an object, got {type(value).__name__}"
    missing = sorted(f for f, required in SHAPES[name].items() if required and f not in value)
    assert not missing, f"{name} in web/src/lib/types.ts declares {missing}, the API does not send them"


def each(values: Any, name: str) -> None:
    assert isinstance(values, list), f"{name}[]: expected a list"
    for value in values:
        conforms(value, name)


def test_the_parser_reads_the_interfaces() -> None:
    assert SHAPES["RunDetail"]["run_id"] is True
    assert SHAPES["Awaiting"]["revisions_left"] is False  # optional
    assert "total" not in SHAPES["MetricsSummary"]  # a field of an inline type, not of the interface
    assert {"RunDetail", "RunSummary", "Application", "Health", "MetricsSummary", "Estimate"} <= set(SHAPES)


@pytest.fixture
async def client(
    tmp_path: Path,
    clean_db: AsyncConnectionPool[Any],
    migrated_url: str,
    fakes: dict[str, FakeChatModel],
) -> Any:
    emb = HashEmbedder(256)
    await ingest_profile(clean_db, ROOT / "data" / "profile.example", emb)
    await build_graph(clean_db, emb, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    fakes["primary"].responder = Script()
    async with serve(api_settings(migrated_url, tmp_path)) as c:
        yield c


async def get(client: httpx.AsyncClient, path: str, **params: Any) -> Any:
    r = await client.get(path, params=params)
    assert r.status_code == 200, (path, r.status_code, r.text[:300])
    return r.json()


async def test_every_response_the_ui_reads_has_the_fields_it_declares(client: httpx.AsyncClient) -> None:
    conforms(await get(client, "/health"), "Health")
    conforms(await get(client, "/models"), "ModelsView")
    estimate = await client.post("/runs/estimate", json={"mode": "full"})
    conforms(estimate.json(), "Estimate")

    run_id = (await client.post("/runs", json={"input": OFFER})).json()["run_id"]
    assert parse_sse((await client.get(f"/runs/{run_id}/events")).text)[-1][0] == "awaiting_approval"
    run = await get(client, f"/runs/{run_id}")
    conforms(run, "RunDetail")
    conforms(run["awaiting"], "Awaiting")
    conforms(run["offer"], "Offer")
    each(run["offer"]["required_skills"], "Requirement")
    each(run["offer"]["salaries"], "Salary")
    conforms(run["match"], "MatchReport")
    each(run["match"]["requirements"], "RequirementMatch")
    each([m["graph_path"] for m in run["match"]["requirements"] if m["graph_path"]], "GraphPath")
    each(run["evidence"], "Evidence")
    assert run["evidence"], "the fake run cites evidence"
    conforms(run["draft"], "Draft")
    conforms(run["review"], "Review")
    each(run["review"]["issues"], "ReviewIssue")
    conforms(run["usage"]["total"], "UsageTotals")
    each(await get(client, "/runs", limit=60), "RunSummary")

    r = await client.post(f"/runs/{run_id}/resume", json={"action": "approve"})
    assert r.status_code in (200, 202), r.text

    async def application() -> Any:
        return (await get(client, "/applications")) or None

    each(await wait_for(application), "Application")
    metrics = await get(client, "/metrics/summary", days=30)
    conforms(metrics, "MetricsSummary")
    documents = await get(client, "/profile/documents")
    conforms(documents, "ProfileDocuments")
    each(documents["documents"], "ProfileDocument")
    conforms(documents["rebuild"], "RebuildProgress")
