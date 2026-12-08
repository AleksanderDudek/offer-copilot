---
status: accepted
date: 2026-12-08
---

# 0006 — Light document parsers by default; docling and Azure Document Intelligence optional

## Context and problem statement
Users upload offers and CVs as PDF/DOCX. docling gives the best layout/table extraction but installs PyTorch and model weights (gigabytes), which would bloat the image and the CI.

## Decision drivers
- uploads work out of the box
- small image
- better parsers available when needed

## Considered options
1. docling as a hard dependency
2. pypdf + python-docx by default, docling/Azure DI as extras behind `DocumentParser`

## Decision outcome
Chosen: **light defaults + optional extras**. `retrieval/parsers.py` sniffs the format from the bytes and takes the first parser in `config/retrieval.yaml: parsers.prefer` that handles it. Installing docling (`uv pip install docling`; kept out of `uv.lock` so the lock and the image stay small) and setting `prefer: [docling, builtin]` switches PDF/DOCX to it without code changes; if docling is missing the built-ins are used with a warning. Azure Document Intelligence plugs in behind the same protocol (v3 stage 16).

### Consequences
- Bad / trade-off: Scanned PDFs (images) need docling/Azure OCR; the light parser reports that the document has no text layer.

## Links
- docs/spec.md §7.1 · `retrieval/parsers.py` · `specs/003-documents-and-chunking`
