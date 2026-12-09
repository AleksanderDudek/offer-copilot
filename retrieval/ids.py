"""The UUID namespace of every profile id (documents, chunks, graph entities): ids are ``uuid5`` of a stable name,
so a re-ingest of unchanged content keeps them. A module of its own so the knowledge graph can mint ids without
importing the parsers and chunkers."""

from __future__ import annotations

import uuid

NAMESPACE = uuid.UUID("6f1d2b1e-9c43-4c1a-9b7e-0ffe1c0c0a11")
