"""The profile re-index job: one at a time, a request during a run schedules one more pass, errors are reported."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from agentkit.llm.embeddings import HashEmbedder
from app.config import PROFILE_EXTENSIONS, Settings
from app.services.profile import ProfileService
from retrieval.parsers import SUPPORTED_SUFFIXES


def test_profile_extensions_match_the_parsers() -> None:
    assert PROFILE_EXTENSIONS == SUPPORTED_SUFFIXES


class Job:
    def __init__(self) -> None:
        self.ingests = 0
        self.graphs = 0
        self.gate = asyncio.Event()
        self.fail = False

    async def ingest(self, pool: Any, folder: Path, embedder: Any) -> dict[str, int]:
        self.ingests += 1
        await self.gate.wait()
        if self.fail:
            raise RuntimeError("parser exploded")
        return {"documents": 2}

    async def graph(self, pool: Any, embedder: Any, taxonomy: Path, extractor: str) -> dict[str, Any]:
        self.graphs += 1
        return {"entities": 5, "extractor": extractor}


def service(tmp_path: Path, job: Job) -> ProfileService:
    settings = Settings(_env_file=None, profile_dir=tmp_path / "profile", profile_rebuild_extractor="rules")
    return ProfileService(None, settings, lambda: HashEmbedder(8), ingest=job.ingest, graph=job.graph)  # type: ignore[arg-type]


async def test_rebuild_is_single_flight_with_one_pending_pass(tmp_path: Path) -> None:
    job = Job()
    svc = service(tmp_path, job)
    first = svc.rebuild()
    await asyncio.sleep(0)
    assert first["status"] == "running" and first["stage"] == "ingest"
    again = svc.rebuild("llm")
    assert again["pending"] is True
    svc.rebuild()  # still one pending pass, not two
    job.gate.set()
    assert svc._task is not None
    await svc._task
    assert job.ingests == 2 and job.graphs == 2
    assert svc.progress["status"] == "done" and svc.progress["graph"] == {"entities": 5, "extractor": "llm"}
    assert svc.progress["ingest"] == {"documents": 2} and svc.progress["pending"] is False


async def test_rebuild_reports_errors(tmp_path: Path) -> None:
    job = Job()
    job.fail = True
    job.gate.set()
    svc = service(tmp_path, job)
    svc.rebuild()
    assert svc._task is not None
    await svc._task
    assert svc.progress["status"] == "error" and "parser exploded" in svc.progress["error"]
    assert job.graphs == 0
    await svc.close()


async def test_each_pass_has_a_cost_limit_and_admin_extractor_is_one_off(tmp_path: Path) -> None:
    from agentkit.llm import BudgetExceededError
    from agentkit.llm.usage import _budget

    seen: list[tuple[str, float | None]] = []

    async def ingest(pool: Any, folder: Path, embedder: Any) -> dict[str, int]:
        return {}

    async def graph(pool: Any, embedder: Any, taxonomy: Path, extractor: str) -> dict[str, Any]:
        budget = _budget.get()
        seen.append((extractor, budget.limit_usd if budget else None))
        if extractor == "llm":
            raise BudgetExceededError("run cost $1.02 reached the limit $1.00")
        return {}

    settings = Settings(_env_file=None, profile_dir=tmp_path / "p", max_cost_per_rebuild_usd=1.0)
    svc = ProfileService(None, settings, lambda: HashEmbedder(8), ingest=ingest, graph=graph)  # type: ignore[arg-type]
    for extractor in ("llm", None):
        svc.rebuild(extractor)  # type: ignore[arg-type]
        assert svc._task is not None
        await svc._task
        if extractor == "llm":
            assert svc.progress["status"] == "error" and "MAX_COST_PER_REBUILD_USD" in svc.progress["error"]
    assert seen == [("llm", 1.0), ("rules", 1.0)]  # the default is the free rules extractor
    assert svc.progress["status"] == "done" and svc.progress["extractor"] == "rules"
