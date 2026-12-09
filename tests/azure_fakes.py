"""In-memory stand-ins for the Azure SDK clients the adapters use (specs/015). They implement only the calls the
adapters make, raise the SDK's own exceptions, and record what they were asked, so a test can check the request as
well as the result. ``fail_with`` makes the next calls raise, to test the adapters' failure paths."""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from azure.ai.documentintelligence.models import AnalyzeResult, DocumentPage, DocumentParagraph
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError

from retrieval.hybrid import rrf


def http_error(
    status: int, message: str = "service says: secret-detail /container/blob-name.pdf"
) -> HttpResponseError:
    """An ``HttpResponseError`` with a status and a message the adapters must not pass on."""
    err = HttpResponseError(message=message)
    err.status_code = status
    return err


@dataclass
class _Downloader:
    data: bytes

    async def readall(self) -> bytes:
        return self.data


@dataclass
class FakeContainerClient:
    """``azure.storage.blob.aio.ContainerClient``: ``upload_blob``, ``download_blob``, ``delete_blob``, ``close``."""

    name: str = "uploads"
    blobs: dict[str, bytes] = field(default_factory=dict)
    calls: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    fail_with: Exception | None = None
    closed: bool = False

    def _maybe_fail(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    async def upload_blob(self, name: str, data: bytes, **kwargs: Any) -> None:
        self.calls.append(("upload_blob", name, kwargs))
        self._maybe_fail()
        if name in self.blobs and not kwargs.get("overwrite"):
            raise HttpResponseError(message="BlobAlreadyExists")
        self.blobs[name] = bytes(data)

    async def download_blob(self, name: str, **kwargs: Any) -> _Downloader:
        self.calls.append(("download_blob", name, kwargs))
        self._maybe_fail()
        if name not in self.blobs:
            raise ResourceNotFoundError(message="The specified blob does not exist.")
        return _Downloader(self.blobs[name])

    async def delete_blob(self, name: str, **kwargs: Any) -> None:
        self.calls.append(("delete_blob", name, kwargs))
        self._maybe_fail()
        if name not in self.blobs:
            raise ResourceNotFoundError(message="The specified blob does not exist.")
        del self.blobs[name]

    async def close(self) -> None:
        self.closed = True


# The layout model's Markdown in its documented shape: HTML tables, page comments, figures and selection marks.
LAYOUT_MARKDOWN = """# Senior Data Engineer

<!-- PageHeader="Acme Corp &mdash; careers" -->

Spark, Airflow, dbt. Build the pipelines behind our pricing models.

<figure>
<figcaption>Figure 1: the team</figcaption>
Our data team at the offsite
</figure>

<table>
<tr><th>Skill</th><th>Years</th></tr>
<tr><td>Python | FastAPI</td><td>8</td></tr>
<tr><td>R&amp;D</td><td rowspan="2">3</td></tr>
</table>

:selected: Remote :unselected: Office

<!-- PageFooter="Acme Corp" -->
<!-- PageNumber="1" -->
<!-- PageBreak -->

## Benefits

Private healthcare, a training budget.
"""


def _page_count(data: bytes) -> int:
    if not data.startswith(b"%PDF-"):
        return 1
    import io

    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(data)).pages)


@dataclass
class _Poller:
    value: AnalyzeResult
    finished: bool

    def result(self, timeout: float | None = None) -> AnalyzeResult | None:
        return self.value if self.finished else None  # as LROPoller: whatever it has when the wait runs out

    def done(self) -> bool:
        return self.finished


@dataclass
class FakeDocumentIntelligenceClient:
    """``azure.ai.documentintelligence.DocumentIntelligenceClient.begin_analyze_document`` with the SDK's own result
    model. ``hang`` makes the analysis never finish (a timeout); ``content`` replaces the Markdown."""

    content: str = LAYOUT_MARKDOWN
    calls: list[dict[str, Any]] = field(default_factory=list)
    fail_with: Exception | None = None
    hang: bool = False

    def begin_analyze_document(self, model_id: str, body: Any, **kwargs: Any) -> _Poller:
        self.calls.append({"model_id": model_id, "body": body, **kwargs})
        if self.fail_with is not None:
            raise self.fail_with
        pages = _page_count(body.bytes_source)
        result = AnalyzeResult(
            api_version="2024-11-30",
            model_id=model_id,
            string_index_type="textElements",
            content=self.content,
            content_format="markdown",
            pages=[DocumentPage(page_number=n, spans=[]) for n in range(1, pages + 1)],
            paragraphs=[DocumentParagraph(content="Senior Data Engineer", spans=[], role="title")],
        )
        return _Poller(result, finished=not self.hang)


_FILTER = re.compile(r"^embedding_model eq '((?:[^']|'')*)'$")
_WORD = re.compile(r"\w+", re.UNICODE)


async def _results(items: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
    for item in items:
        yield item


@dataclass
class FakeSearchClient:
    """``azure.search.documents.aio.SearchClient.search`` over an in-memory index, ranking like a hybrid query: RRF
    over a term-overlap ranking and a cosine ranking of the ``k_nearest_neighbors`` closest vectors, restricted by
    the ``embedding_model eq '…'`` filter. Results are the SDK's dicts (``id`` and ``@search.score``)."""

    documents: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    fail_with: Exception | None = None
    delay_s: float = 0.0
    closed: bool = False
    # documents the service refuses (a partial batch failure)
    fail_keys: set[str] = field(default_factory=set)
    batches: list[tuple[str, int]] = field(default_factory=list)
    activity: Activity = field(default_factory=lambda: Activity())

    async def search(self, search_text: str | None = None, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        self.calls.append({"search_text": search_text, **kwargs})
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if self.fail_with is not None:
            raise self.fail_with
        # "*" without a vector lists everything: the sync reads the keys this way
        if search_text == "*" and not kwargs.get("vector_queries"):
            return _results([{"id": i, "@search.score": 1.0} for i in sorted(self.documents)])
        match = _FILTER.match(kwargs.get("filter") or "")
        model = match.group(1).replace("''", "'") if match else None
        docs = sorted(
            (d for d in self.documents.values() if model is None or d["embedding_model"] == model),
            key=lambda d: d["id"],
        )
        terms = set(_WORD.findall((search_text or "").casefold()))

        def overlap(d: dict[str, Any]) -> int:
            return len(terms & set(_WORD.findall(f"{d['heading']} {d['text']}".casefold())))

        text_ranking = [d["id"] for d in sorted(docs, key=overlap, reverse=True) if overlap(d) > 0]
        rankings = {"text": text_ranking}
        for vq in kwargs.get("vector_queries") or []:
            nearest = sorted(docs, key=lambda d: _cosine(d[vq.fields], vq.vector), reverse=True)
            rankings[vq.fields] = [d["id"] for d in nearest[: vq.k_nearest_neighbors]]
        fused = rrf(rankings)
        top = sorted(fused.items(), key=lambda kv: kv[1], reverse=True)[: kwargs.get("top") or 50]
        return _results([{"id": i, "@search.score": score} for i, score in top])

    async def merge_or_upload_documents(self, documents: list[dict[str, Any]], **kwargs: Any) -> list[Any]:
        return await self._index("merge_or_upload_documents", documents, upsert=True)

    async def delete_documents(self, documents: list[dict[str, Any]], **kwargs: Any) -> list[Any]:
        return await self._index("delete_documents", documents, upsert=False)

    async def _index(self, op: str, documents: list[dict[str, Any]], *, upsert: bool) -> list[Any]:
        from azure.search.documents.models import IndexingResult

        if len(documents) > 1000:
            raise HttpResponseError(message="too many documents in a batch")
        self.batches.append((op, len(documents)))
        self.activity.enter()
        try:
            # lets a concurrent sync interleave, were it not locked
            await asyncio.sleep(self.activity.pause_s)
            if self.fail_with is not None:
                raise self.fail_with
            out = []
            for doc in documents:
                ok = doc["id"] not in self.fail_keys
                if ok and upsert:
                    self.documents[doc["id"]] = {**self.documents.get(doc["id"], {}), **doc}
                elif ok:
                    self.documents.pop(doc["id"], None)
                out.append(IndexingResult(key=doc["id"], succeeded=ok, status_code=200 if ok else 400))
            return out
        finally:
            self.activity.leave()

    async def close(self) -> None:
        self.closed = True


@dataclass
class Activity:
    """Requests in flight across fakes that stand for one service: ``peak`` > 1 means two syncs interleaved."""

    pause_s: float = 0.0
    current: int = 0
    peak: int = 0

    def enter(self) -> None:
        self.current += 1
        self.peak = max(self.peak, self.current)

    def leave(self) -> None:
        self.current -= 1


@dataclass
class FakeSearchIndexClient:
    """``azure.search.documents.indexes.aio.SearchIndexClient``: ``get_index``, ``create_index``, ``delete_index``."""

    indexes: dict[str, Any] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    closed: bool = False

    async def get_index(self, name: str, **kwargs: Any) -> Any:
        self.calls.append(("get_index", name))
        if name not in self.indexes:
            raise ResourceNotFoundError(message=f"index {name} not found")
        return self.indexes[name]

    async def create_index(self, index: Any, **kwargs: Any) -> Any:
        self.calls.append(("create_index", index.name))
        self.indexes[index.name] = index
        return index

    async def delete_index(self, index: Any, **kwargs: Any) -> None:
        name = index if isinstance(index, str) else index.name
        self.calls.append(("delete_index", name))
        self.indexes.pop(name, None)

    async def close(self) -> None:
        self.closed = True


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
