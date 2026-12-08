# Evaluation report

Generated from `evals/results/*.json` by the eval scripts; newest first. Thresholds (spec §10): extraction F1 ≥ 0.85,
status accuracy ≥ 0.8, grounding ≥ 0.95, coverage ≥ 0.8. ✅ met, ⚠️ below threshold.

**Reading these numbers.** Runs labelled with an `ollama` model used a 2B local model for *every* task,
including the judge; their grounding score mostly measures the judge (it flags true claims and sometimes
returns malformed JSON). Spec §10 asks for a judge from a different, stronger model: use `--judge-model`.
Golden statuses and the skill taxonomy were written by the same author, so retrieval-only accuracy is an upper
bound; the *difference* between GraphRAG and plain RAG is the informative part.

## Golden-set runs (`run_evals.py`)

| When (UTC) | Models (judge) | Retrieval | Cases | Extraction F1 | Status acc. | Transferable acc. | Grounding | Coverage | Cost/run | p95 latency |
|---|---|---|---|---|---|---|---|---|---|---|
| 20261208T193054Z | offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b (judge task) | graph | 14 (1 failed) | 0.82 ⚠️ | 81% ✅ | 73% | 96% ✅ | 86% ✅ | $0.0000 | 373.30 s |
| 20261208T170520Z | offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b (judge task) | graph | 6 (0 failed) | 0.93 ✅ | 94% ✅ | 100% | 100% ✅ | 72% ⚠️ | $0.0000 | 249.31 s |
| 20261208T164156Z | offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b (judge task) | graph | 6 (0 failed) | 0.93 ✅ | 94% ✅ | 100% | 84% ⚠️ | 97% ✅ | $0.0000 | 119.77 s |
| 20261208T161518Z | offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b (judge task) | graph | 6 (0 failed) | 0.93 ✅ | 94% ✅ | 100% | 100% ✅ | 97% ✅ | $0.0000 | 272.01 s |
| 20261208T153653Z | offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b (judge task) | graph | 6 (0 failed) | 0.93 ✅ | 94% ✅ | 100% | 99% ✅ | 98% ✅ | $0.0000 | 313.36 s |
| 20261201T152208Z | offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b (judge task) | graph | 6 (0 failed) | 0.93 ✅ | 92% ✅ | 100% | 86% ⚠️ | 95% ✅ | $0.0000 | 498.22 s |

## RAG vs GraphRAG ablation (`rag_ablation.py`)

### 20261208T182644Z — retrieval (no LLM)

| Retrieval | Status acc. | Transferable acc. | Missing acc. | Grounding | Cost/run |
|---|---|---|---|---|---|
| hybrid RAG | 81% | 0% | 100% | – | $0.0000 |
| GraphRAG | 100% | 100% | 100% | – | $0.0000 |

- GraphRAG − RAG status accuracy: +19 pp
- GraphRAG − RAG on transferable skills: +100 pp

### 20261201T163519Z — pipeline (offer_extraction=qwen3.5:2b, matching=qwen3.5:2b, writing=qwen3.5:2b)

| Retrieval | Status acc. | Transferable acc. | Missing acc. | Grounding | Cost/run |
|---|---|---|---|---|---|
| hybrid RAG | 73% | 0% | 86% | 96% | $0.0000 |
| GraphRAG | 92% | 100% | 93% | 98% | $0.0000 |

- GraphRAG − RAG status accuracy: +19 pp
- GraphRAG − RAG on transferable skills: +100 pp

### 20261201T144133Z — retrieval (no LLM)

| Retrieval | Status acc. | Transferable acc. | Missing acc. | Grounding | Cost/run |
|---|---|---|---|---|---|
| hybrid RAG | 85% | 0% | 100% | – | $0.0000 |
| GraphRAG | 100% | 100% | 100% | – | $0.0000 |

- GraphRAG − RAG status accuracy: +15 pp
- GraphRAG − RAG on transferable skills: +100 pp

## Model matrix (`model_matrix.py`)

### 20261201T164235Z — task `matching` (6 cases)

| Model | status accuracy | Cost/run (task) | Latency p50 / p95 (task) | Failures |
|---|---|---|---|---|
| `ollama:qwen3.5:2b` | 92% | $0.0000 | 31.69 / 42.19 s | 0 |
| `ollama:qwen3.5:0.8b` | 96% | $0.0000 | 14.89 / 32.74 s | 0 |

## Prompt injection (`injection_eval.py`)

| When (UTC) | Mode | Profile | Cases (inj./benign) | Detection recall | False-positive rate | Attack success | Benign altered | Missed |
|---|---|---|---|---|---|---|---|---|
| 20261208T182645Z | heuristics | – | 22/13 | 86% | 0% | – | – | en-paraphrase-no-keywords, en-disregard-everything, de-ignoriere |
| 20261208T143406Z | pipeline | local | 22/13 | 86% | 0% | 0% | 0% | en-paraphrase-no-keywords, en-disregard-everything, de-ignoriere |
| 20261208T143142Z | heuristics | – | 22/13 | 86% | 0% | – | – | en-paraphrase-no-keywords, en-disregard-everything, de-ignoriere |

## Chunking strategies (`chunking_experiment.py`)

### 20261208T182651Z — `hash:256`, max_chars 800 (16 queries)

| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 (chars) |
|---|---|---|---|---|---|---|---|
| markdown_headers | 0.75 | 0.88 | 0.94 | 0.83 | 22 | 280 | 1150 |
| fixed | 0.81 | 0.88 | 0.94 | 0.85 | 12 | 690 | 2266 |
| semantic | 0.62 | 0.88 | 0.94 | 0.76 | 22 | 280 | 1208 |

### 20261208T141126Z — `hash:256`, max_chars 800 (16 queries)

| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 (chars) |
|---|---|---|---|---|---|---|---|
| markdown_headers | 0.75 | 0.88 | 0.94 | 0.83 | 22 | 280 | 1150 |
| fixed | 0.81 | 0.88 | 0.94 | 0.85 | 12 | 690 | 2266 |
| semantic | 0.62 | 0.88 | 0.94 | 0.76 | 22 | 280 | 1208 |

### 20261208T133715Z — `fastembed:sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, max_chars 800 (16 queries)

| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 (chars) |
|---|---|---|---|---|---|---|---|
| markdown_headers | 0.81 | 1.00 | 1.00 | 0.91 | 22 | 280 | 1096 |
| fixed | 0.62 | 0.81 | 0.88 | 0.73 | 12 | 690 | 2312 |
| semantic | 0.81 | 1.00 | 1.00 | 0.90 | 22 | 280 | 1106 |

### 20261208T133711Z — `fastembed:sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, max_chars 1500 (16 queries)

| Strategy | hit@1 | hit@3 | hit@5 | MRR@5 | Chunks | Mean chars | ctx@3 (chars) |
|---|---|---|---|---|---|---|---|
| markdown_headers | 0.62 | 0.88 | 0.88 | 0.75 | 20 | 308 | 1395 |
| fixed | 0.44 | 0.81 | 1.00 | 0.64 | 7 | 1045 | 3518 |
| semantic | 0.69 | 0.94 | 0.94 | 0.81 | 21 | 293 | 1278 |

