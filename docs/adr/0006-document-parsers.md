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
Chosen: **light defaults + optional extras**. `retrieval/parsers.py` picks the best available parser per MIME type (`config/retrieval.yaml: parsers.prefer`). `uv sync --extra docling` or `--extra azure` enable the heavier ones without code changes.

### Consequences
- Bad / trade-off: Scanned PDFs (images) need docling/Azure OCR; the light parser reports that the document has no text layer.

## Links
- docs/spec.md §7.1 · `retrieval/parsers.py`
