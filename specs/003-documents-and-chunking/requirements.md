# 003 — Documents, chunking strategies, retrievers: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §7.1 (documents), §8 (retrieval), §16 stage 5  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
The profile could only be Markdown, so a user with a CV in PDF or Word had to convert it by hand. Chunking was
fixed in code (split by headings, 1500 characters) and never measured; changing it silently left a stale index
behind. Search was one function with no place for a reranker or another backend.

## User stories
- As a candidate, I want to drop my CV as PDF or DOCX into the profile, so that I do not have to rewrite it in Markdown.
- As a candidate, I want a clear message when a file cannot be read (scanned PDF, password, wrong format), so that I know what to do.
- As the maintainer, I want to choose the chunking strategy in config and see measured numbers for each, so that the default is chosen on evidence.
- As an operator, I want `/health` to tell me when the index no longer matches the configuration, so that I rebuild it.

## Acceptance criteria
- **AC1** — Given a PDF with a text layer or a DOCX, when the profile is ingested, then its text is indexed
  (DOCX headings become Markdown headings, lists and tables are kept) and the document records the parser used.
- **AC2** — Given a file whose bytes do not match a supported format (a renamed binary, a ZIP that is not DOCX,
  a PDF without text, an encrypted PDF, an oversized file or an archive that expands beyond the limit), when it
  is parsed, then a `ParseError` with a user-readable message is raised; during ingest the file is reported in
  `errors` and its previously indexed chunks are kept.
- **AC3** — Given `config/retrieval.yaml: chunking.strategy` = `markdown_headers` | `fixed` | `semantic`, when
  the profile is ingested, then chunks are produced by that strategy, every chunk records it, and a change of
  strategy re-chunks all documents.
- **AC4** — Given an index built with a different embedding model or chunking strategy than the configuration,
  when `/health` is called, then it reports `reindex_needed` with a warning.
- **AC5** — Given `rerank.enabled`, when `search` runs, then the fused candidates are re-scored by a
  cross-encoder; if the reranker fails, the fused order is returned.
- **AC6** — Given `evals/chunking_experiment.py`, when it runs, then it reports hit@1/3/5, MRR@5, chunk count
  and context size per strategy, and the default in `config/retrieval.yaml` is the measured best.
- **AC7** — Given an uploaded file, when it is stored, then its key is derived from the content hash and a
  sanitised name, never from a client path.

## Out of scope
- OCR for scanned PDFs (docling or Azure Document Intelligence, optional); upload endpoints (stage 11) — the
  blob store and the `uploads` table are ready for them.

## Constitution check
- [x] LLM calls only through `agentkit.llm` — no new LLM calls; embeddings through `get_embedder`
- [x] Data and network access only through MCP tools — search stays behind `mcp-profile-kb.search`
- [x] Provenance — chunk ids stay stable per (document, strategy, position); the graph is rebuilt with the index
- [x] Untrusted input isolated — files are sniffed by content, size/page/expansion limits, no HTML rendering
- [x] Testable without API keys — hash embeddings, hand-built PDF/DOCX fixtures
