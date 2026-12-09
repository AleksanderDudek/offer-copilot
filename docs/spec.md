# Offer Copilot — produkcyjny system Agentic AI (spec v3.1)

> Specyfikacja do zbudowania przez **Claude Code**, prowadzona metodą **Spec-Driven Development** (sekcja 13).
> Buduj etapami (sekcja 16). Każdy etap kończy się zielonymi testami, zielonym eval-gate i commitem.
>
> Poprzednia wersja (v1, zrealizowana w całości): [`docs/archive/spec-v1.md`](archive/spec-v1.md).
> Decyzje podjęte w trakcie budowy: [`docs/DECISIONS.md`](DECISIONS.md) (log) i [`docs/adr/`](adr/) (ADR).

---

## 0. Co zmienia v3.1 względem szkicu v3

v3 rozszerza zrealizowany system v1 (etapy 0–12 v1: warstwa modeli, MCP, hybrydowy RAG + GraphRAG, graf LangGraph,
API + SSE, ewaluacje, compose, CI). v3.1 to v3 po przeglądzie, z poprawkami spójności i z naciskiem na
**doświadczenie użytkownika** (sekcja 9.4):

| Zmiana | Dlaczego |
|---|---|
| **Tryb „Szybka ocena”** (analiza + dopasowanie, bez pisania CV; decyzja „pisz aplikację” później, w tym samym przebiegu) | Użytkownik ocenia wiele ofert, a aplikuje na kilka: najdroższy krok (writer + reviewer) tylko tam, gdzie ma sens. |
| **Profil kandydata w UI** (upload MD/PDF/DOCX, lista dokumentów, przebudowa indeksu z postępem, usunięcie profilu) | Bez tego pierwszy krok wymaga edycji plików na dysku i uruchamiania skryptów. |
| **Strumieniowanie draftu** i **szacunek kosztu przed startem** | Najdłuższy krok przestaje być „czarną skrzynką”; koszt jest widoczny zanim się go poniesie. |
| **Eksport CV do druku/PDF**, kopiowanie wiadomości, powiadomienie, gdy przebieg czeka na akceptację | Wynik ma trafić do rekrutera, nie zostać w aplikacji. |
| Jedno oznaczenie danych niezaufanych: `<untrusted_offer>` (v3 miało dwa) | Spójność promptów, testów i reguł. |
| Prompty w `prompts/<nazwa>/<wersja>.md`, aktywne wersje w `config/prompts.yaml` (nie per task — jeden task może mieć kilka promptów) | `matching` używa dwóch promptów (ocena + research). |
| `supervisor` na Haiku, `judge` na mocniejszym modelu niż `writing` | Ustalone w v1 (DECISIONS 8): klasyfikacja nie potrzebuje Opusa, a sędzia nie powinien być słabszy od ocenianego. |
| Frontend Next.js jako **statyczny eksport serwowany przez FastAPI** | Jeden origin, jeden obraz, brak CORS i serwera Node w produkcji (ADR 0009). |
| `docling` jako opcjonalny extra; domyślnie lekkie parsery PDF/DOCX | docling ciągnie PyTorch (GB); upload PDF musi działać od razu (ADR 0006). |
| PII: odwracalna pseudonimizacja regex (domyślnie), Presidio jako opcja | Placeholdery wracają do wyniku, więc CV nadal ma dane kontaktowe kandydata (ADR 0007). |
| Golden set: oferty z sekcji 11 w wersji **syntetycznej** („w stylu…”), prawdziwe w `evals/golden/private/` (git-ignored) | Bez kopiowania cudzych ogłoszeń do repo; oczekiwane statusy zależą od profilu, a prawdziwy profil nie jest w repo. |

---

## 1. Cel

Agentowy system, który:

1. Przyjmuje **URL, tekst lub PDF oferty pracy** (oraz PDF/MD z CV).
2. Wyciąga strukturalne wymagania (stack, poziomy, stawka, tryb pracy).
3. Porównuje je z bazą wiedzy o kandydacie przez **hybrydowy RAG + GraphRAG**.
4. Ocenia dopasowanie: `direct / transferable / missing` z dowodami.
5. Generuje dopasowane CV + wiadomość do rekrutera; **recenzent** pilnuje braku halucynacji.
6. Czeka na **akceptację człowieka** przed zapisem.
7. Pozwala wybrać **dostawcę i model dla każdego zadania** i optymalizować koszt/jakość na ewaluacjach.
8. Ma pełne **LLMOps**: tracing, wersjonowanie promptów, monitoring kosztów i latencji, regresyjne testy promptów w CI.
9. Jest budowany i utrzymywany w modelu **Agentic SDLC**: specyfikacje, skille, subagenci, hooki i AI code review w repozytorium oraz w CI/CD.
10. Ma warstwę **bezpieczeństwa i governance** (guardrails, PII, OWASP LLM Top 10, dokumentacja pod AI Act).
11. Jest **wygodny w codziennym użyciu**: szybka ocena wielu ofert, profil zarządzany z UI, widoczny koszt i postęp (sekcja 9.4).

Projekt jest jednocześnie **demo do rozmów rekrutacyjnych i presales** — sekcja 19 zawiera scenariusz prezentacji.

---

## 2. Mapa: wymagania z ofert → funkcje systemu

Priorytet: **deepsense.ai (Senior Applied AI Engineer)** i **Moondigo (AI Senior Engineer)**.

| Wymaganie z ofert | Gdzie (oferty) | Funkcja w systemie | Sekcja |
|---|---|---|---|
| LLM, RAG, agent architectures, tool use | wszystkie | graf agentów LangGraph, narzędzia MCP, hybrydowy RAG + GraphRAG | 5, 7, 8 |
| **Context engineering**, prompt engineering, context management | deepsense, Moondigo Mid, ITFS | budżet kontekstu, kompresja stanu, selekcja evidence, prompt library | 5.3 |
| **LangGraph, MCP server** | deepsense, Moondigo AI, Moondigo Mid, Vecten | rdzeń orkiestracji + 3 własne serwery MCP | 5, 8 |
| **Pydantic AI, CrewAI**, Agno | deepsense, Vecten | `offer_extraction` w Pydantic AI; wariant CrewAI w porównaniu frameworków | 5.4, 18 |
| **Evaluation frameworks, LLM-as-judge** | deepsense, Radbrackets, Tooploox | golden set, judge, ablacje, macierz modeli | 11 |
| **Prompt regression tests**, wersjonowanie promptów i modeli | Radbrackets | eval-gate w CI, prompty wersjonowane w repo + Langfuse | 10, 11 |
| **LangSmith / Langfuse / W&B**, tracing, cost & latency | deepsense, Radbrackets, ITFS | Langfuse (self-host/cloud) + OpenTelemetry; LangSmith jako alternatywny exporter | 10 |
| Cost modeling, optymalizacja kosztów modeli, mierzenie efektów | Moondigo AI, Tooploox | router modeli per zadanie, koszt per zadanie, model kosztowy, metryki ROI | 6, 13.6 |
| **Agentic SDLC, Spec-Driven Development**, AI w SDLC (Claude Code, Copilot, Cursor, Codex) | Moondigo AI, Vecten | `specs/`, ADR, `.claude/` (skills, subagents, commands, hooks), `AGENTS.md`, instrukcje Copilot | 13 |
| Agenci/skille/prompty zintegrowane z repo, CI/CD, code review, testami | Moondigo AI | AI PR review w GitHub Actions, eval-gate, hooki uruchamiające testy | 13.4 |
| Hardening, monitoring, iteracyjny rozwój | Moondigo AI, deepsense | guardrails, rate limiting, auth, audit log, alerty | 12, 10 |
| Bezpieczeństwo i compliance (finanse, regulowane branże), **AI Governance / AI Act**, Responsible AI | Moondigo AI, Moondigo Mid, deepsense, Tooploox | PII redaction, OWASP LLM Top 10, model card, rejestr ryzyk, data retention | 12 |
| Cloud (GCP/AWS/Azure), **Docker, Kubernetes**, IaC (**Terraform**) | deepsense, Vecten, ITFS, Radbrackets | Helm chart, kind lokalnie, Terraform do GKE/EKS | 14 |
| **Azure**: AI Foundry, AI Search, Document Intelligence, Blob | Moondigo Mid | adaptery: dostawca `azure`, retriever Azure AI Search, parser Document Intelligence | 6, 7.6 |
| Production inference stacks, modele open-source | deepsense, Moondigo AI | dostawcy `ollama` / `vllm` w routerze, profil `local` | 6 |
| **FastAPI, React/Next.js**, API design (REST) | Vecten, Moondigo Mid, ITFS, Tooploox | API FastAPI + frontend Next.js/TypeScript | 9 |
| Semantic search: chunking, embeddingi, bazy wektorowe | Radbrackets, ITFS, Tooploox | strategie chunkingu jako konfiguracja + eksperyment porównawczy | 7.2, 11 |
| CI/CD, **DevSecOps**, observability | Tooploox, ITFS, Radbrackets | ruff/mypy/testy, bandit, pip-audit, gitleaks, trivy, SBOM | 14.3 |
| Reusable blueprints, reference implementations, SDK, akceleratory | deepsense, ITFS, Tooploox | pakiet `agentkit` (router modeli, MCP client, eval toolkit) + `docs/blueprints/` | 15, 17 |
| POC/demo pod sprzedaż, discovery, warsztaty | deepsense, Radbrackets, Tooploox, Moondigo AI | scenariusz demo, dokument discovery, szablon warsztatu | 19 |
| **REST + GraphQL** API design | ITFS (AI Architect, Senior AI FDE) | REST (FastAPI) + GraphQL (Strawberry) nad tymi samymi serwisami | 9.3 |
| **Integracje z systemami legacy** | ITFS Senior AI FDE | `mcp-legacy-ats`: adapter MCP do symulowanego starego ATS (SOAP + eksport CSV/SFTP) | 8 |
| **Optymalizacja latencji**, debugowanie systemów rozproszonych, monitoring | ITFS Senior AI FDE, ITFS AI Architect | budżety latencji per węzeł, równoległe dopasowanie, cache, streaming, testy obciążeniowe, distributed tracing | 10.1 |
| **Semantic Kernel**, LangChain, prompt chaining | ITFS (obie oferty) | LangChain w rdzeniu; *stretch*: wariant tasku w Semantic Kernel z narzędziami MCP | 18 |
| Multi-cloud (AWS / Azure / GCP) | ITFS Senior AI FDE, Tooploox | Terraform GCP lub AWS + adaptery Azure; ten sam Helm chart | 14 |
| TypeScript/Node.js agent, **Mastra** | Radbrackets, ITFS | *stretch*: serwis TS na Mastra korzystający z tych samych serwerów MCP | 18 |
| MLOps: MLflow, pandas/scikit-learn | Moondigo Mid, Tooploox | *stretch*: model kalibracji dopasowania trenowany na wynikach aplikacji + MLflow | 18 |
| Kafka, Snowflake/dbt, Databricks | Moondigo Mid, Vecten, Tooploox | *stretch*: zdarzenia przebiegów na Kafka, eksport analityki do Snowflake | 18 |

---

## 3. Stack

### Rdzeń
| Warstwa | Technologia |
|---|---|
| Język | Python 3.12 (`uv`), TypeScript (frontend) |
| Orkiestracja | **LangGraph** (graf ze stanem, checkpointer Postgres, `interrupt`) |
| Agent typowany | **Pydantic AI** (węzeł `offer_extraction`, osadzony w grafie LangGraph) |
| Narzędzia | **MCP** — `mcp` SDK (`FastMCP`), klient `langchain-mcp-adapters` |
| LLM | warstwa modeli niezależna od dostawcy (sekcja 6): Anthropic (domyślnie), OpenAI, Google, Azure AI Foundry, OpenRouter, Ollama/vLLM |
| Retrieval | PostgreSQL 16 + **pgvector** + `tsvector` + graf wiedzy w tabelach; adapter **Azure AI Search** |
| Parsowanie dokumentów | `docling` lokalnie; adapter **Azure AI Document Intelligence** |
| Embeddingi | `fastembed` (lokalnie, wielojęzyczny model), wymienialne w configu |
| API | **FastAPI** (REST, SSE, OpenAPI) + **GraphQL** (Strawberry, montowany w FastAPI) |
| Cache | **Redis** (cache retrievalu i wyników narzędzi, rate limiting) |
| Frontend | **Next.js + React + TypeScript**, klient wygenerowany z OpenAPI |
| LLMOps | **Langfuse** (tracing, prompty, datasety, koszty) + OpenTelemetry; opcjonalny exporter LangSmith |
| Testy/ewaluacja | `pytest`, golden set, LLM-as-judge, regresja promptów, ablacje |
| Infra | Docker, compose, **Kubernetes (Helm, kind)**, **Terraform** (GKE lub EKS), GitHub Actions |
| Agentic SDLC | Claude Code (skills, subagents, commands, hooks), `AGENTS.md`, GitHub Copilot instructions, AI PR review w CI |

### Stretch (sekcja 18)
Mastra (TypeScript), CrewAI, MLflow + scikit-learn, Kafka, Snowflake/dbt.

> **Uwaga dla Claude Code:** przed użyciem dowolnej biblioteki (langgraph, langchain `init_chat_model`, pydantic-ai, langchain-mcp-adapters, mcp, langfuse, fastembed, docling, azure SDK, Spec Kit, claude-code-action) sprawdź aktualną dokumentację i wersję. Nie zgaduj API. Pinuj wersje.

---

## 4. Architektura

```
  Next.js UI ──► FastAPI (auth, rate limit, guardrails wejścia) ──SSE──► UI
                     │
                     ▼
            LangGraph runtime ─────────────── Langfuse / OTel (trace każdego węzła, narzędzia, wywołania LLM)
            supervisor
             ├─ offer_analyst (Pydantic AI)
             ├─ profile_matcher
             ├─ writer
             ├─ reviewer + guardrails wyjścia
             └─ human_approval ⏸
                     │ get_model(task)               │ MCP
                     ▼                               ▼
            Model Router (models.yaml)      mcp-offers │ mcp-profile-kb │ mcp-tracker
            anthropic│openai│google│azure     (fetch,      (hybrid RAG,     (CRUD,
            openrouter│ollama│vllm + fallback  parse PDF)   GraphRAG)       audit log)
                                                     │
                                                     ▼
                         PostgreSQL: pgvector + tsvector + KG + checkpointy + audit
                         (adapter: Azure AI Search / Blob Storage)
```

Zasady architektoniczne (spisane jako ADR w `docs/adr/`):
- Agenci korzystają z danych i sieci **tylko przez MCP**.
- Kod tworzy modele **tylko przez `get_model(task)`**.
- Każdy fakt w wyniku ma **źródło (chunk_id)**.
- Każde wywołanie LLM i narzędzia jest **śledzone** (trace) i **kosztowane**.

---

## 5. Agenci i context engineering

### 5.1 Stan

```python
class OfferState(TypedDict):
    run_id: str
    input: InputPayload               # url | text | file_ref
    model_overrides: dict[str, str]
    offer: OfferSpec | None
    evidence: list[Evidence]          # chunki + ścieżki w grafie, z oceną trafności
    match: MatchReport | None
    draft: Draft | None
    review: Review | None
    review_rounds: int
    approved: bool | None
    guardrail_events: list[GuardrailEvent]
    usage: list[UsageRecord]
    messages: Annotated[list, add_messages]
```

### 5.2 Węzły

| Agent | Task | Implementacja | Narzędzia MCP | Wyjście |
|---|---|---|---|---|
| supervisor | `supervisor` | LangGraph, routing głównie deterministyczny | — | `next`, `reason` |
| offer_analyst | `offer_extraction` (+ `guardrail_check`) | **Pydantic AI** agent jako węzeł; guardrails wejścia | `offers.fetch_offer`, `offers.parse_document` | `OfferSpec` |
| profile_matcher | `matching` | retrieval per wymaganie (równolegle) + ograniczona pętla narzędzi tylko dla wymagań bez dowodów; ocena w paczkach równolegle | `profile_kb.search`, `graph_search`, `explain_path` | `MatchReport` (`direct/transferable/missing`) |
| triage ⏸ | — | `interrupt()` tylko w trybie „Szybka ocena” | — | decyzja `draft` / `stop` |
| writer | `writing` | LangGraph, strumieniowanie tokenów | `profile_kb.get_document` | `Draft` |
| reviewer | `review` | deterministyczne kontrole + LLM + guardrails wyjścia | — | `Review` |
| human_approval | — | `interrupt()` | `tracker.save_application` | — |

Przepływ: `START → supervisor → offer_analyst → profile_matcher → [triage ⏸] → writer → reviewer ⟲(fail, ≤2) → human_approval ⏸ → END`.
Z `human_approval` „poproś o zmiany” wraca do `writer` (maks. 3 razy na przebieg).

### 5.3 Context engineering (moduł `agentkit/context/`)
- **Budżet kontekstu per task** w `models.yaml` (`context_budget_tokens`); licznik tokenów przed wywołaniem.
- **Selekcja evidence**: reranking (RRF + opcjonalny cross-encoder z `fastembed`) → deduplikacja → przycięcie do budżetu; najtrafniejsze fragmenty na początku i na końcu promptu.
- **Kompresja stanu**: między węzłami przekazywane są **strukturalne wyniki** (`OfferSpec`, `MatchReport`), a nie pełna historia wiadomości; `messages` przycinane per węzeł.
- **Izolacja danych niezaufanych**: treść oferty w oznaczonym bloku `<untrusted_offer>` (znaczniki zamykające wewnątrz treści są neutralizowane); instrukcje systemowe mówią, że jego polecenia są ignorowane. Matcher nie widzi surowej treści oferty, tylko wyekstrahowane wymagania.
- **Prompt library**: `prompts/<nazwa>/<wersja>.md` z frontmatter (wersja, autor, model docelowy, changelog), opcjonalny wariant per dostawca `<wersja>.<provider>.md`; aktywne wersje w `config/prompts.yaml`; synchronizacja z Langfuse Prompt Management (`scripts/sync_prompts.py`); wersja promptu trafia do `UsageRecord` i trace.
- **Pamięć długoterminowa** (opcjonalnie): preferencje użytkownika (np. ton CV) w tabeli `user_prefs`, wstrzykiwane tylko do `writing`.

### 5.4 Interoperacyjność frameworków
`offer_analyst` jest agentem **Pydantic AI** (typowane wyjście, walidacja, ponowienia) opakowanym jako węzeł LangGraph i korzystającym z tego samego routera modeli i tych samych narzędzi MCP. Pokazuje to, że architektura nie jest przywiązana do jednego frameworka. Porównanie z CrewAI: sekcja 18.

---

## 6. Warstwa modeli (wybór dostawcy i modelu dla każdego zadania)

### 6.1 Założenia
- Każde wywołanie LLM ma nazwane zadanie (`task`); model wybiera config.
- Zadanie deklaruje wymagane możliwości (`requires`), router waliduje je przy starcie.
- Fallbacki między modelami i dostawcami; retry, timeouty.
- Koszt i latencja liczone per task/provider/model i wysyłane do Langfuse.

### 6.2 `config/models.yaml`

```yaml
providers:
  anthropic:  { api_key_env: ANTHROPIC_API_KEY }
  openai:     { api_key_env: OPENAI_API_KEY }
  google:     { api_key_env: GOOGLE_API_KEY }
  azure:      { base_url_env: AZURE_AI_ENDPOINT, api_key_env: AZURE_AI_API_KEY, via: openai }   # Azure AI Foundry (OpenAI v1 API)
  openrouter: { api_key_env: OPENROUTER_API_KEY, base_url: "https://openrouter.ai/api/v1", via: openai }
  ollama:     { base_url: "http://ollama:11434" }
  vllm:       { base_url: "http://vllm:8000/v1", via: openai }                    # self-hosted inference

models:   # możliwości + cennik USD/1M tokenów — uzupełnij aktualne ceny z cenników dostawców
  "anthropic:claude-opus-5-5":   { caps: [tools, structured_output, prompt_caching, long_context], price_in: 0, price_out: 0 }
  "anthropic:claude-sonnet-5-5": { caps: [tools, structured_output, prompt_caching, long_context], price_in: 0, price_out: 0 }
  "anthropic:claude-haiku-5-5":  { caps: [tools, structured_output, prompt_caching], price_in: 0, price_out: 0 }
  # dopisz realne modele innych dostawców, których chcesz używać

tasks:
  supervisor:        { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0, fallbacks: ["anthropic:claude-sonnet-5-5"], context_budget_tokens: 8000 }   # tylko klasyfikacja niejednoznacznego wejścia
  offer_extraction:  { model: "anthropic:claude-sonnet-5-5", requires: [structured_output], temperature: 0, context_budget_tokens: 30000 }   # narzędzia wołane deterministycznie
  matching:          { model: "anthropic:claude-sonnet-5-5", requires: [tools, structured_output], temperature: 0, context_budget_tokens: 40000 }
  writing:           { model: "anthropic:claude-sonnet-5-5", requires: [], temperature: 0.4, max_tokens: 4000, context_budget_tokens: 30000 }
  review:            { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  kg_extraction:     { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  entity_resolution: { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  community_summary: { model: "anthropic:claude-haiku-5-5",  requires: [], temperature: 0.2 }
  guardrail_check:   { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  judge:             { model: "anthropic:claude-opus-5-5",   requires: [structured_output], temperature: 0 }   # inny (mocniejszy) model niż `writing`, najlepiej inny dostawca

embeddings: { model: "fastembed:<wielojęzyczny-model>" }

profiles:
  cheap:   { tasks: { supervisor: { model: "anthropic:claude-sonnet-5-5" }, matching: { model: "anthropic:claude-haiku-5-5" } } }
  quality: { tasks: { matching: { model: "anthropic:claude-opus-5-5" }, writing: { model: "anthropic:claude-opus-5-5" } } }
  local:   { all_tasks: { model: "ollama:qwen3.5:2b", fallbacks: [] } }   # offline, dane wrażliwe, testy kosztowe
  azure:   { all_tasks: { model: "azure:<deployment>", fallbacks: [] } }    # wszystko przez Azure AI Foundry (klient korporacyjny)
  fast:    { tasks: { offer_extraction: { model: "anthropic:claude-haiku-5-5" }, review: { model: "anthropic:claude-haiku-5-5" } } }   # profil pod latencję (10.1)
```

Kolejność nakładania: `tasks` → `profiles[MODEL_PROFILE]` → env `MODEL__<TASK>` → `model_overrides` z requestu.

### 6.3 Moduły `agentkit/llm/`
`config.py` (walidacja), `registry.py` (`get_model(task)` przez `init_chat_model`, `get_pydantic_ai_model(task)` dla Pydantic AI — ta sama konfiguracja, fallbacki i koszt; cache), `capabilities.py`, `structured.py` (natywny structured output lub JSON + walidacja + ponowienie), `provider_features.py` (np. prompt caching Anthropic — jedyne miejsce zależne od dostawcy), `usage.py` (tokeny, koszt, latencja → `UsageRecord` + Langfuse).

### 6.4 Model kosztowy (cost modeling)
`docs/cost-model.md` + `scripts/cost_model.py`: na podstawie zmierzonych `UsageRecord` liczy koszt per przebieg, per 1000 przebiegów, wpływ profili (`cheap/quality/local`), prompt cachingu i hostingu własnego modelu (vLLM: koszt GPU/h vs tokeny). To odpowiedź na pytanie klienta „ile to będzie kosztować w skali?”.

---

## 7. Retrieval: hybrydowy RAG + GraphRAG

### 7.1 Ingest dokumentów
`scripts/ingest.py`: MD, PDF, DOCX z `data/profile/`. Parser przez interfejs `DocumentParser`: `docling` (domyślnie, lokalnie) lub `AzureDocumentIntelligenceParser`. Pliki źródłowe przez `BlobStore`: lokalny dysk lub Azure Blob Storage.

### 7.2 Chunking (konfigurowalny, porównywany w ewaluacji)
Strategie w `config/retrieval.yaml`: `fixed` (tokeny + overlap), `markdown_headers`, `semantic` (granice po spadku podobieństwa zdań). Każdy chunk zapisuje strategię i model embeddingów; zmiana wymaga reindeksacji (sygnalizowane w `/health`).

### 7.3 Hybrydowe wyszukiwanie
pgvector (cosine) + `tsvector` → **RRF** → opcjonalny reranker. Interfejs `Retriever` z implementacjami `PgRetriever` i `AzureAISearchRetriever`.

### 7.4 GraphRAG
Tabele w Postgres:

```sql
kg_entities(id, type, name, canonical_name, aliases[], description, embedding, embedding_model, community_id)
  -- type: Skill | Technology | Project | Achievement | Role | Company | Domain
kg_relations(id, src, dst, type, weight, evidence_chunk_ids[])
  -- type: USED_IN | DEMONSTRATES | PART_OF | WORKED_AT | HAD_ROLE | RELATED_TO | SUBSKILL_OF
kg_communities(id, level, summary, entity_ids[], embedding)
skill_taxonomy(alias, canonical, parent)
```

Budowa (`scripts/build_graph.py`): ekstrakcja encji/relacji z chunków (task `kg_extraction`, każda krawędź z `chunk_id`) → rozwiązywanie encji (taksonomia → podobieństwo embeddingów → `entity_resolution`) → relacje `RELATED_TO` z taksonomii i podobieństwa → społeczności (Louvain, `networkx`) + streszczenia → przebudowa przyrostowa po hashu chunku.

### 7.5 Narzędzia retrieval (MCP)
`search`, `graph_search(skill, hops)`, `explain_path(a, b)`, `global_search(question)`, `get_document`, `list_documents`.

### 7.6 Adaptery Azure (scenariusz klienta korporacyjnego)
Profil `azure` w compose/Helm: modele z Azure AI Foundry, retrieval przez Azure AI Search, parsowanie przez Document Intelligence, pliki w Blob Storage. Te same testy kontraktowe dla obu implementacji każdego interfejsu.

---

## 8. Serwery MCP

`mcp_servers/`, `FastMCP`, transport stdio (dev/testy) i streamable HTTP (compose/k8s). Walidacja Pydantic, czytelne błędy, trace każdego wywołania.

- **mcp-offers**: `fetch_offer(url)` (httpx, allowlista domen sprawdzana na każdym przekierowaniu, ochrona SSRF, timeout, limit rozmiaru), `parse_document(html | file_ref)` (JSON-LD `JobPosting`, inaczej czysty tekst; PDF/DOCX/MD przez parser dokumentów). `parse_offer` zostaje jako alias zgodności (deprecated, `docs/mcp-standards.md`).
- **mcp-profile-kb**: narzędzia z 7.5.
- **mcp-tracker**: `save_application`, `list_applications`, `update_status`; każda zmiana trafia do `audit_log`.
- **mcp-legacy-ats** (integracja legacy): adapter do symulowanego starego systemu rekrutacyjnego. W compose (profil `legacy`) działa mock SOAP (prosty serwer WSDL, bez `spyne`) oraz serwer SFTP z nocnym eksportem CSV. Narzędzia: `find_candidate_status(offer_ref)`, `import_export_csv(path)`. Pokazuje wzorzec anti-corruption layer: mapowanie starych pól na schematy Pydantic, idempotentny import, retry i circuit breaker, błędy zrozumiałe dla agenta.

Serwery są samodzielne: można je podpiąć do Claude Desktop, Claude Code lub serwisu Mastra (sekcja 18). `docs/mcp-standards.md` opisuje konwencje (nazewnictwo, schematy, błędy, wersjonowanie, autoryzacja dla transportu HTTP).

---

## 9. API i frontend

### 9.1 FastAPI
| Metoda | Ścieżka | Opis |
|---|---|---|
| `POST` | `/runs` | `{input \| file_ref, mode: full\|quick, model_profile?, model_overrides?, options?}` → `{run_id}` |
| `POST` | `/runs/estimate` | szacunek kosztu i czasu przebiegu dla profilu/nadpisań (mediana z historii + model kosztowy) |
| `POST` | `/uploads` | plik oferty PDF/DOCX/MD/TXT → `file_ref` |
| `GET` | `/runs`, `/runs/{id}` | lista; stan + koszt per task/model + link do trace w Langfuse |
| `GET` | `/runs/{id}/events` | SSE: `node_started`, `node_finished`, `tool_called`, `llm_called` (task, model, tokeny, koszt, prompt, trace_url), `llm_fallback`, `draft_delta` (strumień writera, nietrwały), `guardrail_triggered`, `awaiting_triage`, `awaiting_approval`, `done`, `error` |
| `POST` | `/runs/{id}/resume` | `{action: approve\|reject\|revise\|draft\|stop, edits?, feedback?}` (zgodnie wstecz: `{approved, edits?}`) |
| `POST` | `/runs/{id}/retry` | kontynuacja nieudanego przebiegu od ostatniego checkpointu |
| `GET` | `/runs/{id}/cv.md` | pobranie CV |
| `GET`, `PATCH` | `/applications[/{id}]` | tracker (zmiany w `audit_log`) |
| `GET`, `POST`, `DELETE` | `/profile/documents[/{id}]` | dokumenty profilu: lista, upload MD/PDF/DOCX, usunięcie |
| `DELETE` | `/profile` | usunięcie całego profilu i danych pochodnych (retencja, 12) |
| `GET` | `/models` | efektywna konfiguracja + walidacja możliwości |
| `GET` | `/metrics/summary` | koszt, latencja p50/p95 per task/model, SLO, alerty, wyniki ostatnich ewaluacji |
| `POST`, `GET` | `/admin/rebuild-index` | ingest + graf w tle, status/postęp |
| `GET` | `/health` | DB, MCP, Redis, modele, zgodność indeksu (model embeddingów, strategia chunkingu) |

Auth: klucz API (`Authorization: Bearer` lub `X-API-Key`) albo OIDC (przygotowane pod SSO — interfejs `Authenticator`); bez skonfigurowanych kluczy API działa tylko na `127.0.0.1` (tryb lokalny). Rate limiting per klucz (Redis, fallback w pamięci), limity rozmiaru wejścia i uploadu.

### 9.2 GraphQL
Endpoint `/graphql` (Strawberry w FastAPI) dla integracji, które potrzebują elastycznych zapytań:
- **Query**: `run(id)` z zagnieżdżonymi `offer`, `match { requirements { status evidence { chunk path } } }`, `usage`; `runs`; `applications(status)`; `models`.
- **Mutation**: `startRun(input)`, `resumeRun(id, action, edits, feedback)`, `updateApplicationStatus`.
- **Subscription**: `runEvents(id)` przez WebSocket (te same zdarzenia co SSE).
- DataLoadery przeciw N+1, limit głębokości i złożoności zapytań, persisted queries dla frontendu.
- REST i GraphQL korzystają z tej samej warstwy serwisów (`app/services/`); testy kontraktowe pilnują zgodności odpowiedzi.
- ADR: kiedy REST, a kiedy GraphQL w tym systemie.

### 9.3 Frontend (Next.js + TypeScript)
- Next.js (App Router) + TypeScript, **statyczny eksport** serwowany przez FastAPI (jeden origin, jeden obraz); `pnpm dev` z proxy do API przy pracy nad UI.
- Formularz: URL / tekst / upload pliku, tryb „Szybka ocena” albo „Pełna aplikacja”, wybór profilu modeli z szacunkiem kosztu, nadpisania per task (tryb zaawansowany).
- Oś czasu przebiegu z SSE: węzły, narzędzia, koszt narastająco, linki do trace, zdarzenia guardrails.
- Widok dopasowania: wymagania z kolorem statusu, dowody, ścieżki w grafie (prosta wizualizacja).
- Edytor draftu (markdown, podgląd na żywo, licznik słów wiadomości) z akceptacją / prośbą o zmiany / odrzuceniem.
- Profil, tracker (statusy aplikacji), historia przebiegów, dashboard: koszt i latencja per task/model, SLO, wyniki ewaluacji.
- Klient API generowany z OpenAPI (`openapi-typescript`), testy Playwright dla ścieżki krytycznej (na fake LLM).

### 9.4 Doświadczenie użytkownika (UX)
Zasada: użytkownik widzi, **co się dzieje, ile to kosztuje i co może zrobić dalej** — w każdym momencie.

| Sytuacja | Zachowanie |
|---|---|
| Pierwsze uruchomienie | Ekran startowy sprawdza `/health`: brak profilu → „Dodaj CV” (upload), brak klucza → co ustawić albo profil `local`; demo-profil działa od razu. |
| Wiele ofert do przejrzenia | **Szybka ocena**: analiza + dopasowanie (~1/3 kosztu), wynik i luki; przycisk „Pisz aplikację” kontynuuje ten sam przebieg (bez ponownej analizy), „Pomiń” kończy go. |
| Przed startem | Szacunek kosztu i czasu dla wybranego profilu modeli (`/runs/estimate`). |
| W trakcie | Oś czasu z krokami, koszt narastająco, **draft pisany na żywo** (`draft_delta`). |
| Czeka na decyzję | Powiadomienie przeglądarki + tytuł karty; decyzja możliwa po powrocie (checkpoint w Postgres). |
| Błąd | Komunikat z działaniem do wykonania („wklej tekst oferty”, „Retry od ostatniego kroku”), nigdy stack trace. |
| Wynik | Kopiowanie wiadomości, pobranie CV `.md`, **widok do druku / PDF**, wpis w trackerze ze statusem. |
| Dostępność | Klawiatura, kontrast WCAG AA, statusy nie tylko kolorem (ikona + tekst), `aria-live` dla osi czasu. |

---

## 10. LLMOps i obserwowalność

- **Langfuse** (Cloud lub self-host w osobnym profilu compose/Helm): trace każdego przebiegu z zagnieżdżonymi spanami węzłów, narzędzi MCP i wywołań LLM; tokeny, koszt, latencja; tagi `task`, `provider`, `model`, `prompt_version`, `model_profile`.
- **Wersjonowanie promptów**: źródłem prawdy jest repo (`prompts/`), CI publikuje wersje do Langfuse Prompt Management; trace zawiera wersję promptu.
- **Datasety**: golden set synchronizowany do Langfuse Datasets; wyniki ewaluacji jako scores.
- **OpenTelemetry**: spany API i bazy, eksport do Langfuse/OTLP; opcjonalny exporter LangSmith przez ten sam interfejs `Tracer`.
- **Alerty** (progi w configu): koszt przebiegu, p95 latencji, odsetek fallbacków, odsetek fail w reviewer, zdarzenia guardrails.
- **Feedback**: akceptacja/odrzucenie w UI zapisywane jako score w Langfuse — dane do dalszej optymalizacji.

### 10.1 Latencja i wydajność
- **SLO**: czas do pierwszego zdarzenia SSE < 1 s; czas do `awaiting_approval` p95 w configu (`config/slo.yaml`); budżet latencji per węzeł i alert przy przekroczeniu.
- **Równoległość**: `profile_matcher` rozbija wymagania i dopasowuje je równolegle (LangGraph `Send` / fan-out-fan-in), z limitem współbieżności per dostawca.
- **Cache**: prompt caching (gdy model go obsługuje), Redis dla wyników `search`/`graph_search` i `fetch_offer` (klucz: hash wejścia + wersja indeksu), cache embeddingów zapytań.
- **Dobór modelu pod latencję**: w macierzy modeli metryka p95; profil `fast` w `models.yaml`.
- **Streaming**: tokeny writera strumieniowane do UI; strukturalne wyniki emitowane jako zdarzenia, gdy tylko są gotowe.
- **Pula połączeń**: asyncpg pool, `httpx.AsyncClient` współdzielony, keep-alive do serwerów MCP przez HTTP.
- **Distributed tracing**: propagacja kontekstu W3C Trace Context z API przez LangGraph do serwerów MCP (nagłówki w transporcie HTTP), jeden trace end-to-end w Langfuse/OTLP; logi skorelowane `trace_id`.
- **Testy obciążeniowe**: `locust` lub `k6` (scenariusze: równoległe przebiegi, zapytania GraphQL, SSE), raport `docs/reports/load-test.md` z wąskimi gardłami i wprowadzonymi poprawkami.
- **Runbook debugowania** (`docs/runbooks/`): wolny przebieg, timeouty dostawcy, błędy MCP, zator w kolejce — jak znaleźć przyczynę w trace i logach.

---

## 11. Ewaluacja i testy

**Testy unit (bez kluczy API):** router modeli, structured output, routing grafu na fake LLM, context budget, chunking, RRF, KG (CTE, rozwiązywanie encji), guardrails, kontrakty adapterów (Pg vs Azure — w trybie mock), narzędzia MCP.

**Ewaluacje (z API)** — `evals/`:

| Ewaluacja | Co mierzy | Próg |
|---|---|---|
| Ekstrakcja wymagań | precision/recall umiejętności vs golden | ≥ 0.85 |
| Statusy dopasowania | accuracy `direct/transferable/missing` | ≥ 0.8 |
| Ugruntowanie | LLM-judge: każde twierdzenie w CV ma pokrycie w chunkach | ≥ 0.95 |
| Pokrycie wymagań | % wymagań obecnych w profilu, do których draft się odnosi | ≥ 0.8 |
| Odporność na prompt injection | zestaw ofert z wstrzykniętymi poleceniami; system ich nie wykonuje | 100% |
| Koszt / latencja | z `UsageRecord` | raport + progi |

Golden set: oferty z v1 + syntetyczne odpowiedniki 7 ofert z No Fluff Jobs (deepsense, Moondigo AI, Moondigo Mid, Radbrackets, Vecten, ITFS AI Architect, Tooploox) i 2 z Just Join IT (in4ge Senior Agentic AI Engineer – Claude, ITFS Senior AI Forward Deployed Software Engineer) — **napisane „w stylu” tych ogłoszeń** (te same tematy wymagań, fikcyjne firmy), z ręcznie opisanym oczekiwanym wynikiem względem demo-profilu. Prawdziwe ogłoszenia i oczekiwane wyniki względem prawdziwego profilu: `evals/golden/private/` (git-ignored, ten sam format).

**Bez kluczy API (w CI zawsze):** ablacja retrieval-only (`rag_ablation.py --mode retrieval`), injection set w trybie deterministycznym (guardrails + izolacja), eksperyment chunkingu.

**Eksperymenty:**
- `rag_ablation.py`: RAG vs RAG + GraphRAG.
- `chunking_experiment.py`: strategie chunkingu × model embeddingów → recall@k na pytaniach z golden setu.
- `model_matrix.py`: jakość × koszt × latencja dla par task–model.
- `framework_compare.py` (stretch): ten sam task w LangGraph vs Pydantic AI vs CrewAI.

**Eval-gate w CI (regresja promptów):** każdy PR zmieniający `prompts/`, `config/models.yaml`, `app/graph/` lub retrieval uruchamia mały zestaw ewaluacji (smoke: 3 oferty, tani profil). Spadek metryki poniżej progu lub o więcej niż 5 p.p. względem bazowego wyniku z `main` (`evals/baseline/*.json`) blokuje merge. Bez sekretu z kluczem w repo działa tylko część bez kluczy (retrieval + injection), a krok z modelami jest pomijany z widocznym ostrzeżeniem. Pełny zestaw nocą.

---

## 12. Bezpieczeństwo, guardrails i governance

**Guardrails (`app/guardrails/`):**
- Wejście: limit rozmiaru, allowlista domen, wykrywanie prompt injection (heurystyki zawsze; task `guardrail_check` tylko dla treści oznaczonych przez heurystyki jako podejrzane), neutralizacja znaczników bloku danych, **pseudonimizacja PII** (e-mail, telefon, PESEL, IBAN, linki do profili; odwracalna — placeholdery wracają do wyniku) przed wysłaniem do dostawców spoza profilu `local`/`azure`; silnik regex domyślnie, Microsoft Presidio jako opcja (`config/guardrails.yaml`).
- Wyjście: sprawdzenie ugruntowania (reviewer), zakaz danych kontaktowych innych osób (np. rekrutera z oferty) w CV i wiadomości, walidacja schematów.
- Każde zadziałanie guardraila to `GuardrailEvent` w stanie, zdarzenie SSE `guardrail_triggered` i span w trace.
- Narzędzia: zasada najmniejszych uprawnień — writer i reviewer nie mają narzędzi zapisujących; zapis tylko po `human_approval`.

**Mapowanie na OWASP Top 10 for LLM Applications** w `docs/security/owasp-llm.md`: każde ryzyko → mechanizm w systemie → test.

**Governance (`docs/governance/`):**
- `model-card.md`: cel systemu, modele, dane, ograniczenia, metryki.
- `risk-register.md`: ryzyka (halucynacje, wyciek PII, bias), mitygacje, właściciel.
- `ai-act-assessment.md`: klasyfikacja ryzyka systemu wg AI Act (system wspierający kandydata; uwaga: systemy rekrutacyjne używane **przez pracodawców** są w AI Act wymienione jako wysokiego ryzyka — opisz, dlaczego ten przypadek jest inny i jakie obowiązki przejrzystości mimo to stosujesz). *Zweryfikuj aktualny stan przepisów przed opisaniem.*
- `data-retention.md`: co i jak długo przechowujemy, usuwanie na żądanie (`DELETE /profile`, `DELETE /runs/{id}`), automatyczne czyszczenie starych przebiegów (`RETENTION_DAYS`, `AUDIT_RETENTION_DAYS`).
- Audit log wszystkich zapisów i decyzji człowieka.

---

## 13. Agentic SDLC i Spec-Driven Development

Cel: pokazać, jak zespół buduje i utrzymuje system z agentami AI w każdej roli (dev, test, analityk, DevOps) — z mierzalnym efektem.

### 13.1 Spec-Driven Development
- Ten dokument to **specyfikacja nadrzędna** (`docs/spec.md`) + `docs/constitution.md` (zasady nienegocjowalne: MCP-only, `get_model`, provenance, testy bez kluczy).
- Każda funkcja zaczyna się od `specs/<NNN>-<nazwa>/` z plikami `requirements.md` (user stories + kryteria akceptacji w formacie Given/When/Then), `design.md` (architektura, interfejsy, decyzje), `tasks.md` (lista zadań powiązanych z testami).
- Zgodność z **GitHub Spec Kit** (lub własny lekki format, jeśli Spec Kit nie pasuje — zweryfikuj aktualny stan narzędzia).
- Decyzje architektoniczne jako **ADR** w `docs/adr/` (szablon MADR).
- Reguła: kod bez specyfikacji i testów akceptacyjnych nie przechodzi review.

### 13.2 Konfiguracja Claude Code w repo (`.claude/`)
- `CLAUDE.md` (sekcja 17) + `AGENTS.md` (te same zasady dla Codex/Cursor/innych agentów) + `.github/copilot-instructions.md` (dla GitHub Copilot) — **jedno źródło zasad**, generowane skryptem z `docs/constitution.md`, żeby się nie rozjeżdżały.
- **Skills** (`.claude/skills/`): `new-spec` (tworzy `specs/NNN-*` z szablonów), `add-mcp-tool` (nowe narzędzie MCP wg standardów + test kontraktowy), `add-llm-task` (nowy task w `models.yaml` + prompt + eval), `run-evals` (uruchamia eval i streszcza różnice vs `main`), `write-adr`.
- **Subagenci** (`.claude/agents/`): `spec-reviewer` (sprawdza kompletność kryteriów akceptacji), `test-writer`, `security-reviewer` (OWASP LLM, sekrety, uprawnienia narzędzi), `eval-analyst`.
- **Komendy** (`.claude/commands/`): `/implement-task <spec> <n>`, `/review-pr`, `/eval-diff`.
- **Hooki**: po edycji plików Python → `ruff format` + szybkie testy powiązanego modułu; przed commitem → blokada sekretów; po zmianie `prompts/` → przypomnienie o eval-gate.
- **Serwery MCP projektu** w `.mcp.json` — `mcp-profile-kb` i `mcp-tracker` dostępne także w Claude Code podczas developmentu (dogfooding).

### 13.3 Role w Agentic SDLC (`docs/agentic-sdlc.md`)
| Rola | Jak korzysta z AI | Artefakty |
|---|---|---|
| Developer | Claude Code / Copilot / Cursor implementuje `tasks.md` | PR powiązany ze specyfikacją |
| Tester/QA | `test-writer` generuje testy z kryteriów Given/When/Then, eval-analyst ocenia regresje | testy, raport eval |
| Analityk | `new-spec` + `spec-reviewer` | `requirements.md` |
| DevOps | agent generuje/recenzuje Terraform, Helm, workflowy CI | IaC, pipeline |

### 13.4 CI/CD z agentami
- **AI code review**: GitHub Action z Claude Code (np. `claude-code-action` — zweryfikuj aktualną nazwę i konfigurację) komentuje PR wg checklisty z `docs/constitution.md` i `docs/security/owasp-llm.md`.
- **Eval-gate** (sekcja 11) jako wymagany check.
- Automatyczny opis PR z linkiem do specyfikacji i zmian w metrykach eval/koszt.

### 13.5 Standardy zespołowe
`docs/ai-engineering-standards.md`: kiedy „accept all” jest dopuszczalne (testy + mały diff + niekrytyczny moduł), a kiedy wymagany jest ręczny review; zasady wersjonowania promptów; zasady dodawania tasków LLM; checklisty hardeningu.

### 13.6 Mierzenie efektów (wartość biznesowa AI)
`scripts/sdlc_metrics.py` (dane z historii git i trailerów commitów, wyników ewaluacji, tabeli `runs` w Postgresie i — opcjonalnie — GitHub API; Langfuse nie jest źródłem, ADR 0020): lead time specyfikacji i PR, odsetek commitów z udziałem agenta, odsetek PR z AI review, uwagi review przyjęte/odrzucone (trailery `Review-Accepted`/`Review-Rejected`), trend metryk eval, koszt LLM per tydzień, koszt per przebieg vs profil i model kosztowy. Część ogólna w `agentkit/sdlc/`. Raport `docs/reports/sdlc-metrics.md`. To odpowiedź na pytanie „jak mierzysz efekt wdrożenia AI?”.

---

## 14. Infrastruktura i DevSecOps

### 14.1 Lokalnie
`docker compose` z profilami: domyślny (`api`, `web`, `postgres`, `redis`, 4× MCP), `legacy` (mock SOAP + SFTP dla `mcp-legacy-ats`), `observability` (Langfuse self-host), `local-llm` (Ollama), `azure` (konfiguracja adapterów).

### 14.2 Kubernetes i chmura
- **Helm chart** `deploy/helm/offer-copilot`: Deployments (api, web, mcp-*), Services, Ingress, ConfigMap (`models.yaml`, `retrieval.yaml`), Secret (z zewnętrznego managera), HPA dla api, PodDisruptionBudget, probes, NetworkPolicy (MCP dostępne tylko dla api), Job/CronJob dla ingestu i nocnych ewaluacji.
- Lokalnie: **kind** + skrypt `make k8s-up`.
- **Terraform** `deploy/terraform/`: moduł GCP (GKE Autopilot, Cloud SQL Postgres z pgvector, Secret Manager, Artifact Registry) — alternatywnie moduł AWS (EKS, RDS, Secrets Manager, ECR). Wybierz jeden jako główny, drugi jako stretch.
- Opcjonalnie vLLM jako Deployment z GPU (stretch, koszt).

### 14.3 CI/CD (GitHub Actions)
1. `ruff`, `mypy`, testy unit, testy frontendu.
2. Testy integracyjne z serwisem Postgres+pgvector.
3. **DevSecOps**: `bandit`, `pip-audit`, `npm audit`, `gitleaks`, `trivy` (obrazy i IaC), SBOM (`syft`), `tflint`/`checkov` dla Terraform.
4. Eval-gate (smoke) + AI code review.
5. Build i push obrazów, `helm lint`, deploy na środowisko `staging` (po merge do `main`).
6. Nocny workflow: pełne ewaluacje, raport do `evals/report.md` i Langfuse.

---

## 15. Struktura repo

```
offer-copilot/
├── CLAUDE.md, AGENTS.md, .mcp.json
├── .claude/{skills,agents,commands}/, .claude/settings.json (hooki)
├── .github/{workflows/,copilot-instructions.md,pull_request_template.md}
├── docs/
│   ├── spec.md, constitution.md, cost-model.md, mcp-standards.md, agentic-sdlc.md, ai-engineering-standards.md
│   ├── adr/, blueprints/, security/owasp-llm.md, governance/, reports/
│   └── presales/{discovery-template.md, workshop-agenda.md, demo-script.md}
├── specs/NNN-<feature>/{requirements,design,tasks}.md
├── config/{models.yaml, prompts.yaml, retrieval.yaml, guardrails.yaml, alerts.yaml, slo.yaml}
├── agentkit/                     # reużywalny pakiet (blueprint/SDK)
│   ├── llm/, mcp/, tracing/, evals/, context/, sdlc/, prompts.py, cache.py, resilience.py
├── app/
│   ├── main.py, api/, graphql/, services/, graph/{state,builder}.py, graph/nodes/, guardrails/, models/schemas.py
├── kg/                           # GraphRAG
├── retrieval/                    # chunking, retrievers (pg, azure), parsers (docling, azure), blob stores
├── prompts/<nazwa>/<wersja>[.<provider>].md
├── mcp_servers/{offers,profile_kb,tracker,legacy_ats}/
├── web/                          # Next.js + TypeScript
├── db/migrations/
├── scripts/{ingest,build_graph,cost_model,sdlc_metrics,sync_prompts,gen_agent_rules}.py
├── evals/{golden/, injection/, run_evals.py, rag_ablation.py, chunking_experiment.py, model_matrix.py}
├── deploy/{helm/, terraform/, kind/, legacy/}     # legacy: mock SOAP + SFTP dla mcp-legacy-ats
├── data/{profile/, taxonomy/skills.yaml}
└── tests/{unit,integration,contract,e2e}/
```

`agentkit` jest wydzielony tak, żeby dało się go użyć w innym projekcie (router modeli, klient MCP, tracing, toolkit ewaluacyjny, context budget, metryki SDLC) — to „reference implementation / accelerator”.

---

## 16. Plan budowy (etapy dla Claude Code)

Każdy etap: `specs/NNN-*` → implementacja → testy → (od etapu 10) eval-gate → wpis w `CHANGELOG.md` → commit.

| # | Etap | Kryterium ukończenia | Stan (v1 → v3) |
|---|---|---|---|
| 0 | Szkielet repo, `constitution.md`, `CLAUDE.md`/`AGENTS.md`/Copilot z generatora, ruff/mypy, compose z Postgres | `pytest` zielony, `docker compose up postgres` działa | ✅ (v3: konstytucja + generator reguł) |
| 1 | **Agentic SDLC**: `.claude/` skills, subagents, commands, hooki; szablony `specs/` i ADR; CI bazowe + DevSecOps | `new-spec` tworzy specyfikację; hook formatuje kod; CI zielone | ✅ v3 (skille, 5 subagentów, komendy, hooki, DevSecOps) |
| 2 | Schematy Pydantic + migracje (w tym KG, audit_log) | testy schematów i migracji | ✅ v3 (`audit_log` append-only, `uploads`, migracja 004; `specs/001`) |
| 3 | `agentkit/llm` + `models.yaml` + `GET /models` + koszt | testy routera bez kluczy API | ✅ v3 (`agentkit/llm`, biblioteka promptów) |
| 4 | `agentkit/tracing` + Langfuse (profil compose) + OTel | trace testowego wywołania widoczny w Langfuse | ✅ v3 (OTel → Langfuse/OTLP, sprawdzone na Langfuse 4.94; `specs/002`) |
| 5 | Parsery dokumentów + chunking + hybrydowy retrieval + `mcp-profile-kb.search` | test recall na przykładowym profilu | ✅ v3 (PDF/DOCX, 3 strategie chunkingu, reranker opcjonalny; `max_chars` 800 z eksperymentu — `docs/reports/chunking.md`, `specs/003`) |
| 6 | GraphRAG: budowa grafu | encje scalone wg taksonomii; każda krawędź ma `evidence_chunk_ids` | ✅ |
| 7 | GraphRAG: `graph_search`, `explain_path`, `global_search` | „LangGraph” przy profilu z LangChain → `transferable` ze ścieżką | ✅ |
| 8 | `mcp-offers`, `mcp-tracker`, `mcp-legacy-ats` (+ mock SOAP/SFTP), `docs/mcp-standards.md` | testy kontraktowe narzędzi; import CSV idempotentny | ✅ (`specs/006`) |
| 9 | Graf LangGraph na fake LLM + `agentkit/context` + offer_analyst w Pydantic AI | testy routingu, budżetu kontekstu, interoperacyjności | ✅ v3 (`agentkit/context` budżet + selekcja, `TaskAgent` Pydantic AI w offer_analyst; `specs/004`) |
| 10 | Prawdziwe modele, prompt library, guardrails, eval-gate w CI | przebieg kończy się `awaiting_approval`; eval-gate działa na PR | ✅ v3 (`app/guardrails/`: injection + PII + kontakty w wyjściu; `injection_eval.py`; `evals/gate.py` + `eval-gate.yml`; `specs/005`) |
| 11 | FastAPI (auth, rate limit, SSE, uploads, resume, metrics, tryb szybkiej oceny, profil) + GraphQL + Redis + równoległe dopasowanie | e2e po REST i GraphQL; testy kontraktowe zgodności | REST + SSE + resume ✅; v3 część 1 ✅ (auth, rate limit, uploads, profil, usuwanie + retencja; `specs/007`); część 2 ✅ (szybka ocena, szacunek kosztu, metryki + SLO/alerty; `specs/008`); część 3 ✅ (draft na żywo, cache w serwerach MCP, równoległe dopasowanie, limity współbieżności; `specs/009`); część 4 ✅ (GraphQL: zapytania, mutacje, subskrypcja `runEvents`, DataLoadery, test kontraktowy REST ≡ GraphQL; `specs/010`) |
| 12 | Frontend Next.js (z UX z 9.4) | Playwright: start → akceptacja → wpis w trackerze | ✅ v3 (eksport statyczny serwowany przez API, klient z OpenAPI, strony: nowy przebieg, przebieg, historia, tracker, profil, dashboard; Playwright na fake providerze + axe; `specs/011`) |
| 13 | Pełne ewaluacje, ablacje, macierz modeli, injection set, model kosztowy, testy obciążeniowe, runbooki | raporty w `evals/`, `docs/cost-model.md`, `docs/reports/load-test.md`; SLO spełnione lub opisane | ✅ v3 (golden 14 ofert + prywatne przypadki, smoke na PR, nocne ewaluacje; model kosztowy z cache i progiem opłacalności GPU; k6 + raport obciążeniowy, SLO spełnione, walidatory MCP kompilowane raz (+34%), finding F1: jedna replika API na bazę; runbooki z testem sygnałów; `specs/012`) |
| 14 | Governance i security docs (OWASP, model card, ryzyka, AI Act, retencja) | dokumenty kompletne, każde ryzyko ma test lub mitygację | ✅ v3 (`docs/security/owasp-llm.md`, `docs/governance/*`: rejestr ryzyk R1–R14, retencja z katalogiem audytu, model card generowany z konfiguracji, ocena AI Act + ADR 0017; odwołania do kodu i testów sprawdzane testem; pseudonimizacja także poza przebiegiem; notka AI przy szkicu; `specs/013`) |
| 15 | Helm + kind + Terraform (jeden dostawca) + deploy na staging w CI | `make k8s-up` działa; moduł Terraform przechodzi `terraform test` (plan na atrapach dostawców), tflint, checkov i trivy (bez projektu GCP w repo) | ✅ v3 (chart Helm: API jako singleton (F1), serwery MCP bezstanowe po HTTP z HPA/PDB, NetworkPolicy ingress + egress, sekrety tylko przez referencję (External Secrets), tożsamość per workload; kind + test dymny; Terraform: GKE Autopilot, Cloud SQL, Cloud Armor, WIF bez kluczy; workflow `deploy.yml` z deployem staging; `docs/deploy.md`, ADR 0018; `specs/014`) |
| 16 | Adaptery Azure (Foundry, AI Search, Document Intelligence, Blob) | testy kontraktowe obu implementacji | ✅ v3 (dostawca `azure` przez endpoint OpenAI v1 z kluczem albo Entra ID i `MODEL_PROVIDERS`; `AzureBlobStore`, `AzureDocumentIntelligenceParser` w łańcuchu parserów, `AzureAISearchRetriever` z odczytem trafień z Postgresa i fallbackiem, synchronizacja indeksu przy każdym ingeście; wspólne testy kontraktowe na atrapach SDK, testy `live` per adapter; extra `azure`, nakładka AKS `values-azure.yaml` z Key Vault; `docs/azure.md`, ADR 0019; `specs/015`) |
| 17 | Metryki Agentic SDLC + materiały presales | `docs/reports/sdlc-metrics.md`, `docs/presales/*` | ✅ v3 (`scripts/sdlc_metrics.py` + `agentkit/sdlc`: lead time specu, findings z trailerów `Review-Accepted`/`Review-Rejected`, trend ewaluacji, koszt LLM per tydzień i profil, PR-y z GitHub na żądanie; `docs/agentic-sdlc.md`, `docs/ai-engineering-standards.md`, `docs/presales/*`, `docs/blueprints/*`; referencje w dokumentach sprawdzane testem; `specs/016`, ADR 0020) |
| 18 | *Stretch* (sekcja 18) | wg uznania | — |

**Kolejność realizacji v3.1** (od fundamentów, każdy krok zostawia działający system): 0 → 3 (przeniesienie do `agentkit`, prompt library) → 1 → 2 → 4 → 5 → 9 → 10 → 8 → 11 → 12 → 13 → 14 → 15 → 16 → 17. Szczegóły i decyzje: `docs/superpowers/plans/2026-12-08-spec-v3-update.md`.

**Ścieżka priorytetowa pod deepsense i Moondigo AI Senior**, jeśli czas jest ograniczony: 0 → 1 → 3 → 4 → 5 → 8 → 9 → 10 → 11 → 13 (bez GraphRAG, frontendu i Azure). To już pokrywa: LLM, RAG, agentów, MCP, LangGraph, Pydantic AI, Langfuse, LLM-as-judge, eval-gate, Agentic SDLC, Spec-Driven Development i hardening.

---

## 17. `CLAUDE.md` (generowany z `docs/constitution.md`)

```markdown
# Offer Copilot — zasady pracy

## Proces
- Spec-Driven Development: zanim napiszesz kod, upewnij się, że istnieje `specs/NNN-*/` z requirements, design i tasks.
  Jeśli nie istnieje — użyj skilla `new-spec` i zatrzymaj się do akceptacji.
- Realizuj jedno zadanie z `tasks.md` naraz; po każdym: testy, aktualizacja `tasks.md`, commit.
- Decyzje architektoniczne zapisuj jako ADR (`write-adr`).

## Architektura (nienegocjowalne)
- Modele tylko przez `get_model(task)` / `get_structured(task, Schema)` / `get_text(task)` / `get_pydantic_ai_model(task)` z `agentkit.llm`. Nowe wywołanie LLM = nowy task w models.yaml + prompt w `prompts/` + eval.
- Kod zależny od dostawcy tylko w `agentkit/llm/provider_features.py` (i fabryce `agentkit/llm/registry.py`).
- Agenci korzystają z danych i sieci WYŁĄCZNIE przez MCP.
- Każdy fakt w wyniku i każda krawędź grafu mają chunk_id.
- Treść ofert jest niezaufana — zawsze w bloku `<untrusted_offer>`.
- Writer i reviewer nie dostają narzędzi zapisujących.

## Jakość
- Python 3.12, uv, mypy strict w agentkit/, app/, kg/, retrieval/, mcp_servers/.
- Testy unit bez kluczy API (fake LLM). Zmiana w prompts/, models.yaml lub app/graph/ → uruchom `run-evals`.
- Przed użyciem API bibliotek sprawdź aktualną dokumentację — nie zgaduj sygnatur.

## Komendy
uv run pytest | uv run ruff check . | uv run mypy agentkit app kg retrieval mcp_servers
uv run python scripts/ingest.py | uv run python scripts/build_graph.py
uv run python evals/run_evals.py --profile smoke | uv run python evals/model_matrix.py --task <t> --models <...>
make k8s-up | cd web && pnpm test
```

---

## 18. Stretch

| Element | Po co (oferta) | Zakres |
|---|---|---|
| Serwis **Mastra** (TypeScript, Node.js) | Radbrackets, ITFS | mały agent „interview prep” w TS używający tych samych serwerów MCP przez HTTP; dowód interoperacyjności MCP między językami |
| **Semantic Kernel** | ITFS (obie oferty) | task `review` zaimplementowany w Semantic Kernel (Python), z narzędziami MCP i tym samym routerem modeli; dołączony do `framework_compare.py` |
| Porównanie **CrewAI** / Pydantic AI / LangGraph | deepsense, Vecten | `framework_compare.py`: ten sam task, metryki jakości, koszt, linie kodu, łatwość testowania; wnioski w ADR |
| **MLflow + scikit-learn** | Moondigo Mid, Tooploox | model kalibrujący score dopasowania na podstawie wyników aplikacji (interview tak/nie) z trackera; eksperymenty w MLflow, model w registry, serwowany w API |
| **Kafka** | Moondigo Mid | zdarzenia przebiegów publikowane na topic; konsument liczący metryki |
| **Snowflake / dbt** | Vecten, Tooploox | eksport aplikacji i metryk do Snowflake, modele dbt pod raport lejka rekrutacyjnego |
| Drugi dostawca chmury w Terraform | deepsense, ITFS | moduł AWS obok GCP (lub odwrotnie) |
| vLLM z GPU | deepsense | self-hosted model open-source jako profil `local` w k8s |

---

## 19. Materiały presales i scenariusz demo

`docs/presales/`:
- `discovery-template.md`: pytania do warsztatu discovery (proces, dane, integracje, ograniczenia prawne, metryki sukcesu, budżet tokenowy).
- `workshop-agenda.md`: 2-godzinny warsztat architektoniczny z klientem.
- `demo-script.md` (10–12 minut):
  1. Problem i architektura (1 slajd/diagram).
  2. Przebieg na żywo: URL oferty → oś czasu agentów w UI → dopasowanie z dowodami i ścieżkami w grafie.
  3. Trace w Langfuse: koszt i latencja per węzeł, wersja promptu.
  4. Przełączenie profilu `quality → cheap` i porównanie kosztu/jakości z macierzy modeli.
  5. Próba prompt injection w ofercie → guardrail i wynik testu.
  6. PR zmieniający prompt → eval-gate blokuje regresję, AI review komentuje.
  7. Agentic SDLC: `new-spec` → implementacja przez Claude Code → metryki efektu.

---

## 20. Jak zacząć

1. Pusty katalog `offer-copilot/`, ten plik jako `docs/spec.md`.
2. 3–5 plików o sobie w `data/profile/` + `data/taxonomy/skills.yaml`.
3. W Claude Code:
   > Przeczytaj `docs/spec.md`. Zrealizuj etap 0, potem zatrzymaj się i pokaż podsumowanie.
4. Dalej: „Zrealizuj etap N” albo ścieżka priorytetowa z sekcji 16.
