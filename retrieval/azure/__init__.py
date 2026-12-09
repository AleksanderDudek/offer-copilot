"""Azure implementations of the retrieval seams (specs/015, docs/azure.md, ADR 0019).

Blob Storage (:mod:`retrieval.azure.blobs`), Document Intelligence (:mod:`retrieval.azure.parser`) and Azure AI
Search (:mod:`retrieval.azure.search`). The SDKs are the optional ``azure`` extra: this package imports them only
inside the adapters, so the default install never loads them, and :mod:`retrieval.backends` checks at start-up
that a selected backend has its SDK and settings.
"""
