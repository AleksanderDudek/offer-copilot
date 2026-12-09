"""One contract for every blob store (specs/015 T3, AC5): the local directory and Azure Blob Storage (on an SDK
fake) must behave the same, so a deployment can switch ``BLOB_STORE`` without the uploads or the retention sweep
noticing."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from azure.core.exceptions import ServiceRequestError

from retrieval.azure.blobs import AzureBlobStore
from retrieval.blobs import (
    BlobNotFoundError,
    BlobStore,
    BlobUnavailableError,
    LocalBlobStore,
    blob_key,
    blob_key_from_uri,
)
from tests.azure_fakes import FakeContainerClient, http_error

PDF = b"%PDF-1.4 offer text"


@pytest.fixture(params=["local", "azure"])
async def store(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[BlobStore]:
    s: BlobStore = (
        LocalBlobStore(tmp_path) if request.param == "local" else AzureBlobStore(FakeContainerClient())
    )
    yield s
    await s.aclose()


async def test_put_returns_a_scheme_uri_with_the_content_key(store: BlobStore) -> None:
    uri = await store.put(PDF, "../../etc/My CV (final).pdf")
    assert uri == f"{store.scheme}://{blob_key(PDF, 'My CV (final).pdf')}"
    assert ".." not in uri and uri.endswith("/My_CV_final_.pdf")
    assert await store.put(PDF, "My CV (final).pdf") == uri  # identical bytes and name: the same blob
    assert await store.put(PDF, "other.pdf") != uri


async def test_round_trip_and_delete_twice(store: BlobStore) -> None:
    uri = await store.put(PDF, "offer.pdf")
    assert await store.get(uri) == PDF
    assert await store.delete(uri) is True
    assert await store.delete(uri) is False
    with pytest.raises(BlobNotFoundError):
        await store.get(uri)


async def test_a_name_with_double_dots_is_a_name_not_a_path(store: BlobStore) -> None:
    uri = await store.put(PDF, "CV..final.pdf")
    assert uri.endswith("/CV..final.pdf")
    assert await store.get(uri) == PDF


@pytest.mark.parametrize(
    "key",
    ["", "../../etc/passwd", "abc/../x", "/etc/passwd", "abc\\x.pdf", "abc//x.pdf", "./x", "abc/."],
)
async def test_unsafe_or_unknown_keys_are_not_found(store: BlobStore, key: str) -> None:
    with pytest.raises(BlobNotFoundError):
        await store.get(f"{store.scheme}://{key}")
    with pytest.raises(BlobNotFoundError):
        await store.get(f"{store.scheme}://{'0' * 32}/missing.pdf")


async def test_another_schemes_uri_is_not_found_and_not_deleted(
    store: BlobStore, caplog: pytest.LogCaptureFixture
) -> None:
    other = "azblob://x/y.pdf" if store.scheme == "local" else "local://x/y.pdf"
    with pytest.raises(BlobNotFoundError):
        await store.get(other)
    with caplog.at_level(logging.WARNING):
        assert await store.delete(other) is False  # a retention sweep over old rows goes on
    assert "another store" in caplog.text and "y.pdf" not in caplog.text


def test_key_parsing_is_shared() -> None:
    assert blob_key_from_uri("azblob://ab/CV..final.pdf", "azblob") == "ab/CV..final.pdf"
    with pytest.raises(BlobNotFoundError):
        blob_key_from_uri("local://ab/x.pdf", "azblob")


# --- Azure only: what reaches the container, and failures -------------------------------------------------


async def test_azure_writes_the_key_into_its_container_with_overwrite() -> None:
    fake = FakeContainerClient()
    store = AzureBlobStore(fake)
    uri = await store.put(PDF, "offer.pdf")
    ((op, name, kwargs),) = fake.calls
    assert op == "upload_blob" and name == blob_key(PDF, "offer.pdf") and kwargs["overwrite"] is True
    assert kwargs["content_settings"].content_type == "application/octet-stream"
    assert fake.blobs == {name: PDF} and uri == f"azblob://{name}"
    await store.aclose()
    assert fake.closed


@pytest.mark.parametrize("status", [429, 500, 503])
async def test_azure_service_failures_are_unavailable_without_the_service_text(status: int) -> None:
    fake = FakeContainerClient()
    store = AzureBlobStore(fake)
    uri = await store.put(PDF, "offer.pdf")
    fake.fail_with = http_error(status)
    for call in (store.put(PDF, "offer.pdf"), store.get(uri), store.delete(uri)):
        with pytest.raises(BlobUnavailableError) as info:
            await call
        message = str(info.value)
        assert f"HTTP {status}" in message
        assert "secret-detail" not in message and "blob-name" not in message and "offer.pdf" not in message


@pytest.mark.parametrize(
    "failure",
    [ServiceRequestError("connection reset at secret-detail"), ConnectionResetError("secret-detail")],
    ids=["sdk-network", "socket"],
)
async def test_azure_network_failures_are_unavailable(failure: Exception) -> None:
    fake = FakeContainerClient()
    store = AzureBlobStore(fake)
    uri = await store.put(PDF, "offer.pdf")
    fake.fail_with = failure
    for call in (store.put(PDF, "offer.pdf"), store.get(uri), store.delete(uri)):
        with pytest.raises(BlobUnavailableError) as info:
            await call
        assert "secret-detail" not in str(info.value)


async def test_a_bug_in_the_adapter_is_not_reported_as_an_outage() -> None:
    fake = FakeContainerClient()
    store = AzureBlobStore(fake)
    uri = await store.put(PDF, "offer.pdf")
    fake.fail_with = TypeError("unexpected keyword argument")
    for call in (store.put(PDF, "offer.pdf"), store.get(uri), store.delete(uri)):
        with pytest.raises(TypeError):
            await call


@pytest.mark.parametrize("auth", ["key", "entra"])
async def test_azure_retries_briefly_so_an_outage_answers_quickly(auth: str) -> None:
    """The SDK's default waits 15, 18 and 24 s between tries: an upload would hang for a minute before its 503."""
    from pydantic import SecretStr

    from retrieval.azure.settings import AzureSettings

    conn = "DefaultEndpointsProtocol=https;AccountName=example;AccountKey=ZXhhbXBsZQ==;EndpointSuffix=core.windows.net"
    settings = AzureSettings(
        _env_file=None,
        azure_storage_container="uploads",
        azure_storage_account_url="https://example.blob.core.windows.net",
        azure_storage_connection_string=SecretStr(conn) if auth == "key" else None,
    )
    store = AzureBlobStore.from_settings(settings)
    try:
        policy = store._container._config.retry_policy
        assert policy.total_retries == 3
        waits = [policy.get_backoff_time({"count": n}) for n in range(3)]
        assert max(waits) <= 8 and sum(waits) <= 18  # 1, 3 and 5 s, each give or take 3 s of jitter
    finally:
        await store.aclose()
