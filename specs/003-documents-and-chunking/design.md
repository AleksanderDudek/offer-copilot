# 003 — Documents, chunking strategies, retrievers: design

## Context
ADR 0006 chose light parsers by default (pypdf, python-docx) with docling / Azure optional. Retrieval was
hybrid (pgvector + full text + RRF) in `retrieval/hybrid.py`.

## Approach
- `retrieval/parsers.py`: `sniff` (magic bytes first: `%PDF-`, ZIP with `word/document.xml`; NUL bytes →
  binary; an extension that lies → error), `DocumentParser` protocol, Markdown/Text (utf-8 → cp1250 → latin-1),
  `PdfParser` (encryption, page limit, text-layer check), `DocxParser` (expansion limit; Title/Heading/List
  styles → Markdown; tables → pipe tables), optional `DoclingParser`; `build_parsers(prefer)` from
  `parsers.prefer` (missing docling → warning, built-ins remain).
- `config/retrieval.yaml` + `retrieval/config.py` (pydantic): parsers, chunking (strategy, max_chars,
  overlap, semantic percentile/min size), search (k, candidates, rrf_k), rerank (enabled, model).
- `retrieval/chunking.py`: `load_doc` parses non-Markdown files; strategies `markdown_headers` (v1 behaviour,
  size cap from config), `fixed` (sliding windows with overlap), `semantic` (sentence embeddings, split where
  the distance between neighbours is above the configured percentile, small groups merged); `scan_profile`
  returns docs and per-file errors.
- Storage: `chunks.chunk_strategy` (migration 004); ingest re-chunks everything when the indexed strategies
  differ from the config; files that fail to parse keep their old chunks.
- `retrieval/retriever.py`: `Retriever` protocol, `PgHybridRetriever` (candidates → RRF → optional
  `FastembedReranker`), `make_retriever` used by `mcp-profile-kb`.
- `retrieval/blobs.py`: `BlobStore` protocol, `LocalBlobStore` (`local://<sha256[:32]>/<safe name>`, atomic
  writes, root confinement).
- `/health`: `knowledge_base` block with `chunk_strategy`, `reindex_needed`, `warning`.

## Alternatives considered
- docling by default — rejected (ADR 0006: gigabytes of dependencies for a feature most users do not need).
- LLM-based "agentic" chunking — rejected: model calls at ingest for no measured gain on structured CVs.

## Risks
- Changing `max_chars` invalidates chunk ids and the graph's provenance → `/health` asks for a rebuild, and
  `POST /admin/rebuild-index` rebuilds both.
