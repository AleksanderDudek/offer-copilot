# 003 — Documents, chunking strategies, retrievers: tasks

- [x] **T1** — parsers + sniffing + limits · AC1, AC2 · `tests/unit/test_documents.py` (`test_sniff_trusts_bytes_not_extensions`, `test_pdf_text_layer`, `test_docx_*`, `test_parser_preferences`)
- [x] **T2** — `config/retrieval.yaml` + `retrieval/config.py` · AC3 · `test_retrieval_config`
- [x] **T3** — chunking strategies, strategy per chunk, re-chunk on change · AC3 · `test_fixed_windows_overlap_and_cover`, `test_semantic_splits_at_topic_change`, `test_scan_profile_mixed_formats`, `tests/integration/test_ingest_search.py::test_strategy_change_rechunks_and_mixed_formats`
- [x] **T4** — `/health` reindex warning · AC4 · `test_health_reports_stale_index`
- [x] **T5** — `Retriever` + optional reranker · AC5 · `test_rerank_reorders_and_degrades`, `test_retriever_passes_search_config`
- [x] **T6** — `LocalBlobStore` · AC7 · `test_local_blob_store`
- [x] **T7** — `evals/chunking_experiment.py`, `docs/reports/chunking.md`, default `max_chars: 800` · AC6
- [x] **T8** — CHANGELOG, spec table

## Verification
```bash
uv run pytest -q tests/unit/test_documents.py tests/integration/test_ingest_search.py
TEST_DATABASE_URL=postgresql://copilot:copilot@localhost:5433/postgres uv run python evals/chunking_experiment.py
```
