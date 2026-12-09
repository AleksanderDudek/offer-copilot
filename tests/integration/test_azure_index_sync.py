"""Azure AI Search index sync (specs/015 T6, AC13): every ingest makes the index a projection of Postgres — created
with the embedder's dimensions, every current chunk uploaded in batches of at most 1000, stale keys deleted, one sync
at a time — and records the synced version; a failure leaves the index `behind` until the next ingest or sweep."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from psycopg_pool import AsyncConnectionPool

from agentkit.llm.embeddings import HashEmbedder
from app.api.routes.system import knowledge_base_health
from app.config import ROOT
from app.services.profile import ProfileService
from app.services.retention import RetentionService
from app.services.uploads import UploadService
from kg.build import build_graph
from kg.repository import ProfileRepository
from mcp_servers.profile_kb.service import ProfileKB
from retrieval.azure.search import SYNC_LOCK, AzureSearchIndex, index_definition, sync_index
from retrieval.blobs import LocalBlobStore
from retrieval.config import RetrievalConfig, get_retrieval_config
from retrieval.ingest import ingest_profile, resync_search_index_if_behind
from tests.api_harness import api_settings
from tests.azure_fakes import Activity, FakeSearchClient, FakeSearchIndexClient, http_error

EXAMPLE = ROOT / "data" / "profile.example"
EMB = HashEmbedder(256)
AZURE = RetrievalConfig(backend="azure_ai_search")
NAME = AZURE.azure_ai_search.index


class Service:
    """One fake search service: the index definition and the documents survive across opened clients."""

    def __init__(self) -> None:
        self.indexes = FakeSearchIndexClient()
        self.search = FakeSearchClient()
        self.opened = 0

    def open(self) -> AzureSearchIndex:
        self.opened += 1
        self.indexes.closed = self.search.closed = False
        return AzureSearchIndex(self.indexes, self.search, NAME)


@pytest.fixture
def service() -> Service:
    return Service()


@pytest.fixture
def azure_backend(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("RETRIEVAL_BACKEND", "azure_ai_search")
    get_retrieval_config.cache_clear()
    yield
    get_retrieval_config.cache_clear()


async def chunk_ids(pool: AsyncConnectionPool[Any]) -> set[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id::text AS id FROM chunks")
        return {r["id"] for r in await cur.fetchall()}


async def cache_version(pool: AsyncConnectionPool[Any]) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT version FROM kb_state")
        row = await cur.fetchone()
    assert row is not None
    return int(row["version"])


async def state(pool: AsyncConnectionPool[Any]) -> tuple[int, int | None]:
    got = await ProfileRepository(pool).search_index_state()
    assert got is not None
    return got


# --- the index and what goes into it ---------------------------------------------------------------------------


async def test_the_ingest_creates_the_index_and_uploads_every_chunk(
    clean_db: AsyncConnectionPool[Any], service: Service, azure_backend: None
) -> None:
    report = await ingest_profile(clean_db, EXAMPLE, EMB, search_index=service.open)
    ids = await chunk_ids(clean_db)
    assert report.search_index == {
        "index": NAME,
        "uploaded": len(ids),
        "deleted": 0,
        "synced_version": (await state(clean_db))[0],
        "error": None,
    }
    assert set(service.search.documents) == ids
    doc = next(iter(service.search.documents.values()))
    assert set(doc) == {"id", "doc_id", "heading", "text", "embedding_model", "embedding"}
    assert doc["embedding_model"] == "hash:256" and len(doc["embedding"]) == 256
    assert all(type(x) is float for x in doc["embedding"])  # JSON-serialisable
    assert service.search.closed and service.indexes.closed  # clients closed after the sync

    (index,) = service.indexes.indexes.values()
    fields = {f.name: f for f in index.fields}
    assert fields["id"].key and fields["doc_id"].filterable and fields["embedding_model"].filterable
    assert fields["heading"].searchable and fields["text"].analyzer_name == "standard.lucene"
    assert (
        fields["text"].hidden
        and fields["heading"].hidden
        and fields["embedding"].hidden
        and not fields["id"].hidden
    )
    assert fields["embedding"].vector_search_dimensions == 256
    profile = index.vector_search.profiles[0]
    (algorithm,) = index.vector_search.algorithms
    assert fields["embedding"].vector_search_profile_name == profile.name
    assert profile.algorithm_configuration_name == algorithm.name and algorithm.parameters.metric == "cosine"


async def test_a_new_embedder_recreates_the_index(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    service.indexes.indexes[NAME] = index_definition(NAME, 128)
    await ingest_profile(clean_db, EXAMPLE, EMB)
    await sync_index(clean_db, EMB, AZURE, service.open)
    assert service.indexes.calls == [("get_index", NAME), ("delete_index", NAME), ("create_index", NAME)]
    await sync_index(clean_db, EMB, AZURE, service.open)
    assert service.indexes.calls[3:] == [("get_index", NAME)]  # same dimensions: left alone


async def test_an_index_with_other_fields_is_never_deleted(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    """A mistyped AZURE_SEARCH_INDEX, or a service shared with another application: the sync refuses."""
    from azure.search.documents.indexes.models import SearchIndex, SimpleField

    foreign = SearchIndex(name=NAME, fields=[SimpleField(name="sku", type="Edm.String", key=True)])
    service.indexes.indexes[NAME] = foreign
    await ingest_profile(clean_db, EXAMPLE, EMB)
    report = await sync_index(clean_db, EMB, AZURE, service.open)
    assert report.error is not None and "not this app's index" in report.error
    assert service.indexes.indexes[NAME] is foreign and ("delete_index", NAME) not in service.indexes.calls
    assert not service.search.documents


async def test_an_index_from_before_hidden_fields_is_recreated(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    old = index_definition(NAME, 256)
    for f in old.fields:
        f.hidden = False
    service.indexes.indexes[NAME] = old
    await ingest_profile(clean_db, EXAMPLE, EMB)
    await sync_index(clean_db, EMB, AZURE, service.open)
    assert ("delete_index", NAME) in service.indexes.calls
    hidden = {f.name for f in service.indexes.indexes[NAME].fields if f.hidden}
    assert hidden == {"heading", "text", "embedding"}


async def test_uploads_go_in_batches_of_at_most_1000(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    doc = uuid.uuid4()
    vector = np.ones(256, dtype=np.float32)
    async with clean_db.connection() as conn:
        await conn.execute(
            "INSERT INTO documents (id, path, title, content, content_hash) VALUES (%s, 'big.md', 'Big', 'x', 'h')",
            (doc,),
        )
        async with conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO chunks (id, doc_id, ord, text, content_hash, embedding, embedding_model) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'hash:256')",
                [
                    (uuid.uuid4(), doc, n, f"chunk {n}", hashlib.sha256(str(n).encode()).hexdigest(), vector)
                    for n in range(2500)
                ],
            )
    report = await sync_index(clean_db, EMB, AZURE, service.open)
    assert report.uploaded == 2500 and report.error is None
    assert service.search.batches == [("merge_or_upload_documents", n) for n in (1000, 1000, 500)]


async def test_keys_postgres_no_longer_has_leave_the_index(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    ghost = str(uuid.uuid4())
    service.search.documents[ghost] = {"id": ghost, "text": "left over", "embedding_model": "hash:256"}
    first = await sync_index(clean_db, EMB, AZURE, service.open)
    assert first.deleted == 1 and ghost not in service.search.documents

    async with clean_db.connection() as conn:
        cur = await conn.execute(
            "DELETE FROM documents WHERE path = 'projects.md' RETURNING (SELECT count(*) FROM chunks c "
            "WHERE c.doc_id = documents.id) AS n"
        )
        row = await cur.fetchone()
    assert row is not None and row["n"] > 0
    second = await sync_index(clean_db, EMB, AZURE, service.open)
    assert second.deleted == row["n"] and set(service.search.documents) == await chunk_ids(clean_db)


# --- versions, failures and retries --------------------------------------------------------------------------


async def test_deleting_the_profile_drops_its_chunks_from_the_index(
    clean_db: AsyncConnectionPool[Any],
    service: Service,
    azure_backend: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DELETE /profile re-indexes at once and that ingest syncs: the deleted profile's text leaves the search
    service with it (docs/governance/data-retention.md), not at the next sweep."""
    monkeypatch.setattr(AzureSearchIndex, "from_settings", classmethod(lambda cls, config, s: service.open()))
    settings = api_settings("postgresql://unused", tmp_path)
    settings.profile_dir.mkdir()
    (settings.profile_dir / "cv.md").write_text(
        "# Own CV\n\nTwelve years of Rust and embedded firmware at Northwind.\n", encoding="utf-8"
    )
    profile = ProfileService(clean_db, settings, lambda: EMB)
    profile.rebuild()
    await profile._await_rebuild()
    own = await chunk_ids(clean_db)
    assert own and own <= set(service.search.documents)

    await profile.delete_profile()
    await profile._await_rebuild()
    left = set(service.search.documents)
    assert not own & left
    assert left == await chunk_ids(clean_db)  # the demo profile, indexed again
    assert not any("Northwind" in doc["text"] for doc in service.search.documents.values())


async def test_a_sync_moves_the_version_and_records_it(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    version, synced = await state(clean_db)
    assert (
        synced is None or synced < version
    )  # kb_state outlives clean_db; the ingest moved the version past it
    caches_before = await cache_version(clean_db)
    report = await sync_index(clean_db, EMB, AZURE, service.open)
    assert report.synced_version == version and await state(clean_db) == (version, version)
    assert await cache_version(clean_db) > caches_before  # results ranked by the old index leave the caches


async def test_a_graph_build_after_the_sync_leaves_the_index_in_step(
    clean_db: AsyncConnectionPool[Any], service: Service, azure_backend: None
) -> None:
    """The index copies chunks only: rebuilding the knowledge graph (every re-index does, after the ingest) moves the
    caches' version, not the chunks', so /health stays ok and the sweep has nothing to sync."""
    report = await ingest_profile(clean_db, EXAMPLE, EMB, search_index=service.open)
    assert report.search_index is not None and report.search_index["error"] is None
    await build_graph(clean_db, EMB, ROOT / "data" / "taxonomy" / "skills.yaml", extractor="rules")
    kb = ProfileKB(clean_db, EMB, retriever=_NoSearch())
    assert await kb.search_index_status() == "ok"
    opened = service.opened
    assert await resync_search_index_if_behind(clean_db, EMB, open_index=service.open) is None
    assert service.opened == opened


async def test_a_write_during_the_sync_keeps_the_index_behind(
    clean_db: AsyncConnectionPool[Any], service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    upload = service.search.merge_or_upload_documents

    async def edit_meanwhile(documents: list[dict[str, Any]], **kwargs: Any) -> list[Any]:
        async with clean_db.connection() as conn:  # a profile edit lands after the sync read its snapshot
            await conn.execute("UPDATE documents SET title = title || ' (edited)' WHERE path = 'cv.md'")
        return await upload(documents, **kwargs)

    monkeypatch.setattr(service.search, "merge_or_upload_documents", edit_meanwhile)
    report = await sync_index(clean_db, EMB, AZURE, service.open)
    assert report.error is None and report.synced_version is None  # uploaded, but not recorded as synced
    version, synced = await state(clean_db)
    assert synced is None or synced < version


async def test_a_failed_sync_leaves_the_index_behind_until_the_next_try(
    clean_db: AsyncConnectionPool[Any], service: Service, azure_backend: None, tmp_path: Path
) -> None:
    service.search.fail_with = http_error(503)
    report = await ingest_profile(clean_db, EXAMPLE, EMB, search_index=service.open)
    assert report.search_index is not None
    assert report.search_index["error"] == "HttpResponseError (HTTP 503)"
    assert report.search_index["synced_version"] is None and "secret-detail" not in str(report.search_index)

    kb = ProfileKB(clean_db, EMB, retriever=_NoSearch())
    stats = await kb.stats()
    assert stats["search_index"] == "behind"
    health = knowledge_base_health(stats, EMB.model_id)
    assert health["search_index"] == "behind" and "Azure AI Search index is behind" in health["warning"]

    service.search.fail_with = None
    service.search.fail_keys = {next(iter(await chunk_ids(clean_db)))}  # one document refused: still behind
    partial = await resync_search_index_if_behind(clean_db, EMB, open_index=service.open)
    assert partial is not None and partial["error"].startswith("SearchSyncError (1 of ")
    assert await kb.search_index_status() == "behind"

    service.search.fail_keys = set()

    async def resync() -> dict[str, Any] | None:
        return await resync_search_index_if_behind(clean_db, EMB, open_index=service.open)

    settings = api_settings("postgresql://unused", tmp_path)
    sweep = RetentionService(
        clean_db,
        _NoThreads(),
        UploadService(clean_db, LocalBlobStore(tmp_path), 10_000_000),
        settings,
        resync,
    )
    out = await sweep.sweep()
    assert out["search_index"]["error"] is None and await kb.search_index_status() == "ok"
    assert "search_index" not in await sweep.sweep()  # in sync: the sweep leaves it alone
    opened = service.opened
    assert await resync() is None and service.opened == opened


async def test_two_syncs_take_turns(clean_db: AsyncConnectionPool[Any]) -> None:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    activity = Activity(pause_s=0.05)
    first, second = Service(), Service()
    for s in (first, second):
        s.search.activity = activity
    reports = await asyncio.gather(
        sync_index(clean_db, EMB, AZURE, first.open), sync_index(clean_db, EMB, AZURE, second.open)
    )
    assert activity.peak == 1  # the advisory lock serialised them
    assert sorted(r.synced_version or 0 for r in reports)[0] > 0 and all(r.error is None for r in reports)


async def test_a_sync_gives_up_while_another_holds_the_lock(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    async with clean_db.connection() as holder:
        await holder.execute("SELECT pg_advisory_lock(%s)", (SYNC_LOCK,))
        try:
            report = await sync_index(
                clean_db,
                EMB,
                AZURE,
                lambda: AzureSearchIndex(service.indexes, service.search, NAME, lock_wait_s=0.3),
            )
        finally:
            await holder.execute("SELECT pg_advisory_unlock(%s)", (SYNC_LOCK,))
    assert report.error is not None and "another sync held the lock" in report.error
    assert service.indexes.calls == [] and service.search.documents == {}  # nothing touched while waiting


async def test_a_hung_sync_times_out_and_the_next_one_runs(
    clean_db: AsyncConnectionPool[Any], service: Service
) -> None:
    await ingest_profile(clean_db, EXAMPLE, EMB)
    service.search.activity.pause_s = 30  # the upload never answers
    hung = await sync_index(
        clean_db, EMB, AZURE, lambda: AzureSearchIndex(service.indexes, service.search, NAME, timeout_s=0.2)
    )
    assert hung.error == "TimeoutError" and hung.synced_version is None
    service.search.activity.pause_s = 0
    again = await sync_index(
        clean_db, EMB, AZURE, lambda: AzureSearchIndex(service.indexes, service.search, NAME, lock_wait_s=1)
    )
    assert again.error is None and again.synced_version == (await state(clean_db))[0]  # the lock was released


async def test_the_postgres_backend_never_calls_azure(clean_db: AsyncConnectionPool[Any]) -> None:
    def refuse() -> AzureSearchIndex:
        raise AssertionError("no Azure client on the pg backend")

    get_retrieval_config.cache_clear()
    report = await ingest_profile(clean_db, EXAMPLE, EMB, search_index=refuse)
    assert report.search_index is None
    assert await resync_search_index_if_behind(clean_db, EMB, open_index=refuse) is None
    assert (await ProfileKB(clean_db, EMB, retriever=_NoSearch()).stats())["search_index"] is None


class _NoSearch:
    async def search(self, query: str, k: int | None = None) -> list[Any]:
        return []

    async def aclose(self) -> None:
        return None


class _NoThreads:
    async def adelete_thread(self, thread_id: str) -> None:  # retention days are 0: never called
        raise AssertionError("unexpected")
