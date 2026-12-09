"""Settings of the Azure adapters, from the environment and ``.env`` (``.env.example`` lists them).

Every key is optional: without it the adapter authenticates with Microsoft Entra ID (``DefaultAzureCredential``).
Keys are ``SecretStr`` so that a ``repr`` or a log line never shows them. Which backends are used is chosen
elsewhere (``BLOB_STORE``, ``retrieval.backend``, ``parsers.prefer``); these settings only say where they are.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureSettings(BaseSettings):
    # env_ignore_empty: `AZURE_SEARCH_API_KEY=` in .env means "no key" (Entra ID), not an empty key
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Blob Storage (BLOB_STORE=azure): account URL + container with Entra ID, or a connection string with a key
    azure_storage_account_url: str | None = None
    azure_storage_container: str | None = None
    azure_storage_connection_string: SecretStr | None = None
    # Azure AI Search (retrieval.backend: azure_ai_search)
    azure_search_endpoint: str | None = None
    azure_search_api_key: SecretStr | None = None
    # overrides retrieval.azure_ai_search.index: one index per environment on a shared search service
    azure_search_index: str | None = None
    # Document Intelligence (parsers.prefer names azure_document_intelligence); Entra ID needs the custom subdomain
    azure_document_intelligence_endpoint: str | None = None
    azure_document_intelligence_key: SecretStr | None = None
    # One request to an Azure service (connect + read); the SDKs retry within their own policies
    azure_timeout_s: float = Field(default=30.0, gt=0, le=600)


@lru_cache(maxsize=1)
def get_azure_settings() -> AzureSettings:
    return AzureSettings()
