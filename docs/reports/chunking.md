# Chunking strategies — experiment and decision

**Date:** 2026-12-08 · **Script:** `evals/chunking_experiment.py` · **Results:** `evals/results/*-chunking.json`,
`evals/report.md` · **Decision:** `markdown_headers`, `max_chars: 800` (`config/retrieval.yaml`)

## Question
Which chunking strategy and chunk size give the matcher the right evidence from the candidate profile at the
lowest context cost? v1 split Markdown by headings with a 1500-character cap and never measured it.

## Method
- Profile: `data/profile.example` (CV, projects, notes in Markdown).
- 16 labelled queries (`evals/retrieval/queries.yaml`): offer requirements in Polish and English, each with a
  phrase that a correct chunk must contain (exact skills, transferable skills, preferences such as remote work
  and B2B salary).
- For every strategy a throw-away database is created, the profile is ingested with that strategy and
  `PgHybridRetriever` (vector + full text, RRF) answers the queries. No LLM.
- Embeddings: `fastembed:sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (the default local model).
- Metrics: hit@k (a chunk in the top k contains the phrase), MRR@5, chunk count, mean chunk length and
  **ctx@3** — characters the top 3 results put into the prompt. Bigger chunks contain more phrases by
  construction, so hit rates are read together with ctx@3.

## Results

`max_chars: 1500` (v1 default)

| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 |
|---|---|---|---|---|---|---|---|
| markdown_headers | 0.62 | 0.88 | 0.88 | 0.75 | 20 | 308 | 1395 |
| fixed (overlap 200) | 0.44 | 0.81 | 1.00 | 0.64 | 7 | 1045 | 3518 |
| semantic | 0.69 | 0.94 | 0.94 | 0.81 | 21 | 293 | 1278 |

`max_chars: 800`

| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 |
|---|---|---|---|---|---|---|---|
| **markdown_headers** | **0.81** | **1.00** | **1.00** | **0.91** | 22 | 280 | **1096** |
| fixed (overlap 200) | 0.62 | 0.81 | 0.88 | 0.73 | 12 | 690 | 2312 |
| semantic | 0.81 | 1.00 | 1.00 | 0.90 | 22 | 280 | 1106 |

600 gave the same numbers as 800; 1000 the same as 1500. Re-run: `uv run python evals/chunking_experiment.py
[--max-chars N]` with `TEST_DATABASE_URL` pointing at a Postgres server with pgvector.

## Reading
- The misses at 1500 were the long "achievements" sections: one chunk mixed prompt caching, ticket triage and
  team size, and its embedding sat between topics. At 800 those sections split into focused chunks.
- `fixed` windows lose the heading context and cost 2–3× more prompt per query; their hit@5 only looks good
  because each window holds more text.
- `semantic` matches `markdown_headers` on this profile because a well-structured CV already breaks at topic
  boundaries. It should help on unstructured uploads (PDF exports without headings), and costs one embedding
  call per sentence at ingest.
- Retrieval-only RAG vs GraphRAG ablation (`evals/rag_ablation.py --mode retrieval`) gave the same result at
  1500 and 800 (status accuracy 85% hybrid RAG / 100% GraphRAG over 6 golden offers): the graph is built from
  entities, which are found either way, and the smaller chunks do not cost the graph any evidence.

## Decision
`markdown_headers` with `max_chars: 800`: best ranking (MRR 0.91), lowest context per query, no ingest-time
model calls. `semantic` stays available for profiles without structure. Changing the strategy or the size
changes chunk ids, so `/health` reports `reindex_needed` until the index is rebuilt.

## Limits
16 queries over one example profile written by the same author as the queries: the comparison between
strategies is informative, the absolute numbers are an upper bound. Re-run on a real profile before
changing the default again.
