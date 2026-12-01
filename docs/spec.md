# Offer Copilot — system multi-agentowy: Claude + LangGraph + MCP + GraphRAG

> Specyfikacja do zbudowania przez **Claude Code**. Buduj etapami (sekcja 12).
> Każdy etap kończy się zielonymi testami i commitem.
>
> Odstępstwa i decyzje podjęte w trakcie budowy: [`docs/DECISIONS.md`](DECISIONS.md).

---

## 1. Cel

Agentowy system, który:

1. Przyjmuje **URL lub treść oferty pracy**.
2. Wyciąga z niej strukturalne wymagania (stack, poziomy, stawka, tryb pracy).
3. Porównuje je z **bazą wiedzy o kandydacie** przez **hybrydowy RAG + GraphRAG** (graf: umiejętności ↔ projekty ↔ osiągnięcia ↔ firmy).
4. Liczy dopasowanie, wskazuje luki i **umiejętności pokrewne** (np. brak LangGraph, ale jest LangChain + multi-agent → luka „transferowalna”, a nie „brak”).
5. Generuje **dopasowane CV (markdown)** + krótką wiadomość do rekrutera.
6. Puszcza wynik przez **agenta-recenzenta** (pętla poprawek, maks. 2 iteracje).
7. Przed zapisem aplikacji pyta człowieka o akceptację (**human-in-the-loop**).
8. Pozwala **dla każdego zadania osobno wybrać dostawcę i model** (Anthropic, OpenAI, Google, OpenRouter, lokalny Ollama) i porównywać jakość/koszt na ewaluacjach.

**Poza zakresem (MVP):** rozbudowany frontend, wielu użytkowników, automatyczne wysyłanie aplikacji.

---

## 2. Stack

| Warstwa | Technologia |
|---|---|
| Język | Python 3.12, `uv` |
| LLM | **Warstwa modeli niezależna od dostawcy** (sekcja 5) na `langchain` `init_chat_model`; domyślnie Claude (`langchain-anthropic`), dodatkowo `langchain-openai` (OpenAI + OpenRouter przez `base_url`), `langchain-google-genai`, `langchain-ollama` |
| Orkiestracja | **LangGraph** (graf ze stanem, supervisor, checkpointer, `interrupt`) |
| Narzędzia | **MCP** — własne serwery na oficjalnym SDK `mcp` (`FastMCP`), podpięte przez `langchain-mcp-adapters` |
| Retrieval | PostgreSQL 16 + **pgvector** (wektory) + `tsvector` (pełny tekst) + **graf wiedzy w tabelach Postgres** (rekurencyjne CTE); `networkx` do wykrywania społeczności |
| Embeddingi | lokalnie `fastembed` (wielojęzyczny model z listy obsługiwanej przez fastembed), wymienialne przez tę samą warstwę konfiguracji |
| API | **FastAPI** + SSE |
| Dane | PostgreSQL (aplikacje, przebiegi, checkpointy `langgraph-checkpoint-postgres`) |
| Testy / ewaluacja | `pytest`, `pytest-asyncio`, golden set, LLM-as-judge, **macierz model × zadanie**, **ablacja RAG vs GraphRAG** |
| Jakość | `ruff`, `mypy` |
| Infra | Docker, `docker compose`, GitHub Actions; opcjonalnie Kubernetes |

> **Uwaga dla Claude Code:** przed instalacją sprawdź w dokumentacji aktualne wersje i API (`langgraph`, `langchain` → `init_chat_model`, `langchain-anthropic`, `langchain-openai`, `langchain-mcp-adapters`, `mcp`, `fastembed`). Nie zgaduj sygnatur. Pinuj wersje w `pyproject.toml`.

---

## 3. Architektura

```
            ┌──────────────┐      SSE       ┌──────────────────────────────┐
 Użytkownik │  FastAPI     │◄──────────────►│ LangGraph runtime            │
 ─────────► │  /runs ...   │                │  supervisor                  │
            └──────┬───────┘                │   ├─ offer_analyst           │
                   │                        │   ├─ profile_matcher         │
                   │                        │   ├─ writer                  │
                   │                        │   ├─ reviewer                │
                   │                        │   └─ human_approval ⏸        │
                   │                        └───────┬──────────────────────┘
                   │                                │ get_model(task)
                   │                        ┌───────▼──────────────────────┐
                   │                        │ Model Router (models.yaml)   │
                   │                        │ anthropic│openai│google│     │
                   │                        │ openrouter│ollama + fallback │
                   │                        └──────────────────────────────┘
                   │                                │ MCP
                   │            ┌───────────────────┼───────────────────┐
                   │            ▼                   ▼                   ▼
                   │      mcp-offers         mcp-profile-kb        mcp-tracker
                   │                      (hybrid RAG + GraphRAG)
                   ▼                                ▼
             PostgreSQL: pgvector + tsvector + kg_entities/kg_relations + checkpointy
```

Zasady:
- **Agenci nie dotykają bazy ani sieci bezpośrednio** — tylko przez narzędzia MCP.
- **Żaden kod nie tworzy klienta modelu bezpośrednio** — tylko `get_model(task)` z warstwy modeli.

---

## 4. Agenci (węzły grafu)

Stan grafu (`app/graph/state.py`):

```python
class OfferState(TypedDict):
    run_id: str
    input: str                      # URL albo surowy tekst oferty
    model_overrides: dict[str, str] # opcjonalne nadpisania task -> "provider:model" dla tego przebiegu
    offer: OfferSpec | None
    evidence: list[Evidence]        # chunki + ścieżki w grafie
    match: MatchReport | None
    draft: Draft | None
    review: Review | None
    review_rounds: int
    approved: bool | None
    usage: list[UsageRecord]        # tokeny i koszt per wywołanie (task, provider, model)
    messages: Annotated[list, add_messages]
```

| Agent | Zadanie (task w `models.yaml`) | Narzędzia MCP | Wejście → wyjście |
|---|---|---|---|
| **supervisor** | `supervisor` | — | Routing. Deterministyczny tam, gdzie się da (krawędzie warunkowe); LLM tylko przy niejednoznaczności. Strukturalna decyzja `next`, `reason`. |
| **offer_analyst** | `offer_extraction` | `offers.fetch_offer`, `offers.parse_offer` | Oferta → `OfferSpec` (tytuł, firma, stawka, waluta, umowa, tryb, `required_skills[{name, level}]`, `nice_to_have[]`, obowiązki). |
| **profile_matcher** | `matching` | `profile_kb.search`, `profile_kb.graph_search`, `profile_kb.explain_path` | `OfferSpec` → `evidence[]` + `MatchReport`: per wymaganie status `direct / transferable / missing`, score 0–100, uzasadnienie z cytatem (id chunku) i, dla `transferable`, ścieżką w grafie. |
| **writer** | `writing` | `profile_kb.get_document` | `MatchReport` + `evidence` → `Draft` (CV markdown + wiadomość ≤ 120 słów). **Zero wymyślonego doświadczenia.** |
| **reviewer** | `review` | — | `Review{passed, issues[]}`: ugruntowanie w evidence, pokrycie wymagań, długość, język. Fail i `review_rounds < 2` → writer. |
| **human_approval** | — | `tracker.save_application` | `interrupt()`; wznowienie przez `POST /runs/{id}/resume`. |

Przepływ:

```
START → supervisor → offer_analyst → profile_matcher → writer → reviewer
                                              ↑__(fail, rounds<2)__│
                                                       (pass / rounds=2) → human_approval ⏸ → END
```

---

## 5. Warstwa modeli: wybór dostawcy i modelu dla każdego zadania

### 5.1 Założenia
- Każde wywołanie LLM w aplikacji ma **nazwane zadanie** (`task`). Model dla zadania wybiera się w configu, nie w kodzie.
- Zmiana dostawcy dla zadania = zmiana jednej linii w `config/models.yaml` (albo zmienna env / nadpisanie per przebieg).
- Każde zadanie deklaruje **wymagane możliwości** modelu; router sprawdza je przy starcie i odrzuca złą konfigurację, zanim cokolwiek się uruchomi.
- Fallbacki: lista zapasowych modeli (także u innego dostawcy) przy błędach 429/5xx/timeout.
- Koszt liczony per zadanie, dostawcę i model — podstawa do optymalizacji.

### 5.2 `config/models.yaml`

```yaml
providers:
  anthropic:  { api_key_env: ANTHROPIC_API_KEY }
  openai:     { api_key_env: OPENAI_API_KEY }
  google:     { api_key_env: GOOGLE_API_KEY }
  openrouter: { api_key_env: OPENROUTER_API_KEY, base_url: "https://openrouter.ai/api/v1", via: openai }
  ollama:     { base_url: "http://ollama:11434" }

# Katalog modeli: możliwości + cennik (USD / 1M tokenów). Uzupełnij aktualne ceny z cenników dostawców.
models:
  "anthropic:claude-opus-5-5":   { caps: [tools, structured_output, prompt_caching, long_context], price_in: 0, price_out: 0 }
  "anthropic:claude-sonnet-5-5": { caps: [tools, structured_output, prompt_caching, long_context], price_in: 0, price_out: 0 }
  "anthropic:claude-haiku-5-5":  { caps: [tools, structured_output, prompt_caching], price_in: 0, price_out: 0 }
  # przykłady innych dostawców — dopisz realne nazwy modeli, których chcesz używać:
  # "openai:<model>":       { caps: [tools, structured_output], ... }
  # "openrouter:<vendor/model>": { caps: [tools, structured_output], ... }
  # "ollama:<model>":       { caps: [structured_output], price_in: 0, price_out: 0 }

tasks:
  supervisor:        { model: "anthropic:claude-opus-5-5",   requires: [structured_output], temperature: 0,   fallbacks: ["anthropic:claude-sonnet-5-5"] }
  offer_extraction:  { model: "anthropic:claude-sonnet-5-5", requires: [tools, structured_output], temperature: 0 }
  matching:          { model: "anthropic:claude-sonnet-5-5", requires: [tools, structured_output], temperature: 0 }
  writing:           { model: "anthropic:claude-sonnet-5-5", requires: [], temperature: 0.4, max_tokens: 4000 }
  review:            { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  kg_extraction:     { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  entity_resolution: { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }
  community_summary: { model: "anthropic:claude-haiku-5-5",  requires: [], temperature: 0.2 }
  judge:             { model: "anthropic:claude-haiku-5-5",  requires: [structured_output], temperature: 0 }

embeddings:
  model: "fastembed:<wielojęzyczny-model>"   # zmiana modelu = reindeksacja (nazwa modelu zapisywana przy wektorach)

# Gotowe profile przełączane przez MODEL_PROFILE=cheap|quality|local
profiles:
  cheap:   { tasks: { supervisor: { model: "anthropic:claude-sonnet-5-5" }, matching: { model: "anthropic:claude-haiku-5-5" } } }
  quality: { tasks: { matching: { model: "anthropic:claude-opus-5-5" }, writing: { model: "anthropic:claude-opus-5-5" } } }
  local:   { tasks: {} }  # np. wszystko na ollama do pracy offline / testów kosztowych
```

Kolejność nakładania: `tasks` → `profiles[MODEL_PROFILE]` → env `MODEL__<TASK>=provider:model` → `model_overrides` z requestu.

### 5.3 Implementacja (`app/llm/`)

| Plik | Odpowiedzialność |
|---|---|
| `config.py` | Wczytanie i walidacja YAML (Pydantic), nakładanie profili i nadpisań. |
| `registry.py` | `get_model(task, overrides=None) -> BaseChatModel`. Buduje model przez `init_chat_model("provider:model", ...)`, dla `openrouter` → klient OpenAI z `base_url`. Dokleja `.with_fallbacks([...])`, retry i timeout. Cache instancji. |
| `capabilities.py` | Sprawdzenie `requires ⊆ caps` przy starcie (`/health` też to raportuje). |
| `structured.py` | `get_structured(task, Schema)` — opakowanie `with_structured_output`; jeśli model nie ma natywnego structured output → tryb JSON + walidacja Pydantic + 1 ponowienie z błędem walidacji. |
| `provider_features.py` | Funkcje specyficzne dla dostawcy włączane tylko, gdy są w `caps` (np. prompt caching Anthropic dla długich promptów systemowych). Reszta kodu nie wie, który to dostawca. |
| `usage.py` | Callback zbierający tokeny z `usage_metadata` → `UsageRecord(task, provider, model, in, out, cost_usd, latency_ms)`; agregaty per przebieg w `GET /runs/{id}`. |

Prompty: `app/graph/prompts/<task>.md`; opcjonalny wariant per dostawca `<task>.<provider>.md` (np. inny styl instrukcji dla modelu lokalnego). Loader wybiera wariant, jeśli istnieje.

### 5.4 Optymalizacja per zadanie
Narzędzie `evals/model_matrix.py` uruchamia golden set dla wskazanych zadań z różnymi modelami i tworzy tabelę **jakość × koszt × latencja** dla każdej pary zadanie–model. Na tej podstawie ustawiasz `tasks` w YAML. Przykład:

```bash
uv run python evals/model_matrix.py --task matching \
  --models anthropic:claude-sonnet-5-5,anthropic:claude-haiku-5-5,openrouter:<vendor/model>
```

---

## 6. GraphRAG

### 6.1 Po co graf obok wektorów
Zwykły RAG odpowiada na „który fragment jest podobny do zapytania”. Dopasowanie do oferty wymaga też odpowiedzi na pytania o **relacje**:
- *W których projektach realnie użyłem X i z jakim efektem?* (umiejętność → projekt → osiągnięcie)
- *Czego nie mam, ale mam coś pokrewnego?* (LangGraph ← podobne do → LangChain, a ten był użyty w projekcie Y)
- *Jakie mam doświadczenie na poziomie architektury, a jakie tylko użytkowe?* (rola w projekcie)

### 6.2 Model grafu (tabele w Postgres)

```sql
kg_entities(
  id uuid pk, type text,           -- Skill | Technology | Project | Achievement | Role | Company | Domain
  name text, canonical_name text,  -- po rozwiązaniu encji (np. "k8s" → "Kubernetes")
  aliases text[], description text,
  embedding vector, embedding_model text,
  community_id int null
)
kg_relations(
  id uuid pk, src uuid fk, dst uuid fk,
  type text,                       -- USED_IN | DEMONSTRATES | PART_OF | WORKED_AT | HAD_ROLE | RELATED_TO | SUBSKILL_OF
  weight real, evidence_chunk_ids uuid[]   -- każda krawędź ma źródło w chunku (provenance)
)
kg_communities(id int pk, level int, summary text, entity_ids uuid[], embedding vector)
skill_taxonomy(alias text pk, canonical text, parent text null)   -- seed: ręczny słownik + uzupełniany przez LLM
```

Postgres zamiast osobnej bazy grafowej: jeden serwis, transakcje, a przy grafie profilu jednej osoby (setki–tysiące węzłów) rekurencyjne CTE w zupełności wystarczą. *Stretch:* adapter do Neo4j za tym samym interfejsem repozytorium.

### 6.3 Pipeline budowy grafu (`scripts/build_graph.py`, po `ingest.py`)
1. **Ekstrakcja** (task `kg_extraction`): dla każdego chunku LLM zwraca encje i relacje wg schematu Pydantic, z `chunk_id` jako źródłem. Prompt zawiera listę dozwolonych typów — bez wymyślania nowych.
2. **Rozwiązywanie encji**: najpierw `skill_taxonomy` (aliasy), potem podobieństwo embeddingów nazw (próg np. 0.9) → kandydaci do scalenia; niejednoznaczne przypadki rozstrzyga task `entity_resolution`.
3. **Relacje pokrewieństwa**: `RELATED_TO` między technologiami z taksonomii (`parent`) + podobieństwo embeddingów opisów (z wagą).
4. **Społeczności** (`networkx` Louvain) → `community_summary` dla każdej (np. „Agentic AI / MCP”, „Backend Python”) — do pytań ogólnych typu „jaki jest mój profil?”.
5. Idempotentność: hash chunku → przebudowa tylko zmienionych dokumentów.

### 6.4 Retrieval (narzędzia w `mcp-profile-kb`)

| Narzędzie | Działanie |
|---|---|
| `search(query, k=6)` | Hybrydowy RAG: pgvector + `tsvector`, łączone przez RRF. |
| `graph_search(skill, hops=2, k=8)` | 1) mapuje wymaganie na encje (taksonomia → embedding nazwy); 2) przechodzi 1–2 skoki rekurencyjnym CTE (Skill → Project → Achievement/Role, Skill → RELATED_TO → Skill → Project); 3) zwraca encje, ścieżki i chunki źródłowe; 4) łączy z wynikiem `search` przez RRF. Zwraca `match_type: direct / transferable / none`. |
| `explain_path(from_entity, to_entity)` | Najkrótsza ścieżka z dowodami — do uzasadnień w `MatchReport`. |
| `global_search(question)` | Wyszukiwanie po streszczeniach społeczności (pytania ogólne o profil). |
| `get_document(doc_id)`, `list_documents()` | Jak wcześniej. |

Wszystkie wyniki zawierają `chunk_ids`, więc reviewer i ewaluacja ugruntowania sprawdzają fakty tak samo jak przy zwykłym RAG.

### 6.5 Graf oferty (opcjonalnie w MVP)
`offer_analyst` mapuje `required_skills` na kanoniczne nazwy z `skill_taxonomy` — porównanie oferta ↔ profil idzie po kanonicznych encjach, a nie po surowym tekście.

---

## 7. Serwery MCP

`mcp_servers/`, każdy jako `FastMCP`. Transport: **stdio** lokalnie i w testach, **streamable HTTP** w compose. Walidacja Pydantic, czytelne błędy, logowanie wywołań.

- **`mcp-offers`**: `fetch_offer(url)` (httpx, timeout 15 s, allowlista domen z env, limit 2 MB), `parse_offer(html)` (JSON-LD `JobPosting` jeśli jest, inaczej czysty tekst przez `selectolax`).
- **`mcp-profile-kb`**: narzędzia z sekcji 6.4.
- **`mcp-tracker`**: `save_application`, `list_applications`, `update_status` (`draft / sent / interview / rejected / offer`).

Serwery MCP **nie wołają LLM w czasie zapytań** (graf budowany offline skryptem), więc zostają szybkie i deterministyczne. Skrypty budowy grafu korzystają z tej samej warstwy `app/llm`.

---

## 8. API (FastAPI)

| Metoda | Ścieżka | Opis |
|---|---|---|
| `POST` | `/runs` | `{input, model_profile?, model_overrides?: {task: "provider:model"}}` → `{run_id}` |
| `GET` | `/runs/{id}/events` | SSE: `node_started`, `tool_called`, `llm_called` (task, provider, model, tokeny, koszt), `node_finished`, `awaiting_approval`, `done`, `error` |
| `GET` | `/runs/{id}` | Stan + podsumowanie kosztu per task/model |
| `POST` | `/runs/{id}/resume` | `{approved, edits?}` |
| `GET` | `/applications` | Tracker |
| `GET` | `/models` | Efektywna konfiguracja task → model (po profilach i nadpisaniach) + wynik walidacji możliwości |
| `POST` | `/admin/rebuild-graph` | Uruchamia ingest + budowę grafu w tle |
| `GET` | `/health` | DB, serwery MCP, konfiguracja modeli |

`GET /` — prosta strona HTML: pole na URL, wybór profilu modeli, log SSE z kosztem na żywo, Akceptuj/Odrzuć.

---

## 9. Struktura repo

```
offer-copilot/
├── CLAUDE.md
├── docs/spec.md                 # ten plik
├── pyproject.toml
├── .env.example
├── config/models.yaml
├── docker-compose.yml           # api, postgres(pgvector), 3× mcp, opcjonalnie ollama (profile compose)
├── Dockerfile
├── app/
│   ├── main.py, config.py
│   ├── api/routes.py
│   ├── llm/{config,registry,capabilities,structured,provider_features,usage}.py
│   ├── graph/{state,builder}.py
│   ├── graph/nodes/{supervisor,offer_analyst,profile_matcher,writer,reviewer,approval}.py
│   ├── graph/prompts/*.md
│   ├── models/schemas.py
│   ├── mcp_client.py
│   └── observability.py
├── kg/                          # logika grafu współdzielona przez skrypty i mcp-profile-kb
│   ├── schema.py, extract.py, resolve.py, communities.py, repository.py, retrieval.py
├── mcp_servers/{offers,profile_kb,tracker}/server.py
├── db/migrations/
├── scripts/{ingest,build_graph}.py
├── data/profile/                # pliki .md o kandydacie (prawdziwe dane w .gitignore)
├── data/taxonomy/skills.yaml    # seed aliasów i rodziców umiejętności
├── evals/
│   ├── golden/*.yaml
│   ├── run_evals.py, model_matrix.py, rag_ablation.py
├── tests/{unit,integration}/
└── .github/workflows/{ci,evals}.yml
```

---

## 10. Ewaluacja i testy

**Unit (bez kluczy API):**
- router modeli: nakładanie profili/nadpisań, walidacja `requires`, fallback po symulowanym 429, liczenie kosztu,
- `structured.py`: ścieżka natywna i ścieżka JSON + ponowienie,
- graf LangGraph na fake LLM (routing, limit rund recenzji, `interrupt`),
- KG: rozwiązywanie encji na taksonomii, CTE przejść na małym grafie testowym, RRF,
- narzędzia MCP z testową bazą.

**Ewaluacja (z API):** `evals/golden/` — 5–10 ofert (w tym Senior Agentic AI Engineer – Claude z Just Join IT) z oczekiwanymi wymaganiami, statusami `direct/transferable/missing` i lukami.

| Metryka | Jak | Próg |
|---|---|---|
| Ekstrakcja wymagań | precision/recall umiejętności vs golden | ≥ 0.85 |
| Trafność statusów dopasowania | accuracy `direct/transferable/missing` | ≥ 0.8 |
| Ugruntowanie | LLM-judge (task `judge`): każde twierdzenie w CV ma pokrycie w chunkach | ≥ 0.95 |
| Pokrycie wymagań | % wymagań obecnych w profilu, do których draft się odnosi | ≥ 0.8 |
| Koszt / przebieg, latencja p95 | z `UsageRecord` | raport + alert |

**Ablacja RAG vs GraphRAG** (`rag_ablation.py`): ten sam golden set z `profile_matcher` ograniczonym do `search` vs `search + graph_search`. Raportuje różnicę w trafności statusów (szczególnie `transferable`) i ugruntowaniu.

**Macierz modeli** (`model_matrix.py`): sekcja 5.4. Wyniki zapisywane w `evals/results/*.json` + `evals/report.md`, żeby porównywać zmiany promptów, modeli i retrievalu w czasie.

> Judge powinien być innym modelem (najlepiej od innego dostawcy) niż oceniany task, żeby ograniczyć efekt „model ocenia sam siebie” — ustawiasz to w `tasks.judge`.

---

## 11. Gotowość produkcyjna

- Konfiguracja przez env + `config/models.yaml`; sekrety tylko w env. Brak klucza dostawcy, którego nie używa żadne zadanie, nie blokuje startu.
- Retry z backoffem, timeouty per zadanie, fallbacki między modelami/dostawcami, `recursion_limit` grafu.
- Checkpointer Postgres — `resume` działa po restarcie.
- Logi JSON z `run_id`, węzłem, narzędziem, `task/provider/model`, tokenami, kosztem.
- Prompt caching (Anthropic) włączany przez `provider_features`, tylko gdy model go ma.
- Ochrona przed prompt injection z ofert: treść oferty jako oznaczony blok danych; prompt systemowy ignoruje instrukcje z oferty; writer bez narzędzi zapisujących; ekstrakcja KG z dokumentów profilu (zaufanych), nie z ofert.
- Zmiana modelu embeddingów → wykrywana po `embedding_model` → wymagana reindeksacja (komunikat w `/health`).
- `docker compose up` stawia: `api`, `postgres`, 3 serwery MCP; `--profile local` dodaje `ollama`.
- CI: `ruff` → `mypy` → testy unit + integracyjne (serwis Postgres z pgvector) → build obrazu. Ewaluacje jako `workflow_dispatch`.
- *Stretch:* k8s, Langfuse/OpenTelemetry, adapter Neo4j, graf oferty z pełną ekstrakcją, routing modelu w locie zależny od trudności zadania (np. długość/złożoność oferty → Haiku vs Sonnet).

---

## 12. Plan budowy (etapy dla Claude Code)

| # | Etap | Kryterium ukończenia |
|---|---|---|
| 0 | Szkielet: `uv`, katalogi, `config.py`, `CLAUDE.md`, ruff/mypy, compose z Postgres+pgvector | `docker compose up postgres` działa, `pytest` przechodzi |
| 1 | Schematy Pydantic + migracje (w tym tabele KG) | testy schematów i migracji |
| 2 | **Warstwa modeli** `app/llm/` + `config/models.yaml` + `GET /models` | testy routera, profili, nadpisań, fallbacku, kosztu — bez kluczy API |
| 3 | `mcp-offers` | testy z mock HTTP, allowlista i limity |
| 4 | Ingest + hybrydowy RAG (`search`) w `mcp-profile-kb` | zapytanie „MCP server” zwraca właściwy chunk z przykładowego profilu |
| 5 | **GraphRAG — budowa**: `kg/extract`, `kg/resolve`, taksonomia, `build_graph.py` | na przykładowym profilu powstaje graf; encje scalone wg taksonomii; każda krawędź ma `evidence_chunk_ids` |
| 6 | **GraphRAG — retrieval**: `graph_search`, `explain_path`, `global_search` + społeczności | test: „LangGraph” przy profilu z LangChain → `transferable` ze ścieżką |
| 7 | `mcp-tracker` | CRUD w testach integracyjnych |
| 8 | Graf LangGraph na fake LLM | testy routingu bez klucza API |
| 9 | Prawdziwe modele przez `get_model(task)` + narzędzia MCP; prompty w plikach | ręczny przebieg kończy się `awaiting_approval`; `usage` wypełnione |
| 10 | FastAPI: `/runs` (z `model_overrides`), SSE, `/resume`, checkpointer, strona HTML | e2e: start → zdarzenia z kosztem → akceptacja → wpis w trackerze |
| 11 | Ewaluacje: `run_evals`, `rag_ablation`, `model_matrix` | raporty generują się; progi spełnione lub luki opisane |
| 12 | Produkcja: Dockerfile, pełny compose (+ profil `local` z Ollama), CI, logi | `docker compose up` stawia całość; CI zielone |
| 13 | *(stretch)* k8s, tracing, Neo4j, routing zależny od trudności | wg uznania |

Każdy etap: implementacja → testy zielone → wpis w `CHANGELOG.md` → commit.

---

## 13. Zawartość `CLAUDE.md` (etap 0)

```markdown
# Offer Copilot — zasady pracy

- Pracuj etapami z `docs/spec.md` sekcja 12. Nie idź dalej, dopóki testy etapu nie są zielone.
- Python 3.12, uv. Typy wszędzie, mypy strict w `app/`, `kg/`, `mcp_servers/`.
- Przed użyciem API bibliotek (langgraph, langchain init_chat_model, langchain-anthropic,
  langchain-openai, langchain-mcp-adapters, mcp, fastembed) sprawdź aktualną dokumentację.
- NIGDY nie twórz klienta modelu bezpośrednio (ChatAnthropic, ChatOpenAI...). Zawsze
  `get_model(task)` / `get_structured(task, Schema)` z `app/llm`. Nowe wywołanie LLM = nowy task w models.yaml.
- Kod poza `app/llm/provider_features.py` nie może zależeć od konkretnego dostawcy.
- Agenci korzystają z danych i sieci WYŁĄCZNIE przez narzędzia MCP.
- Każda encja i relacja w grafie wiedzy musi mieć źródłowy chunk_id.
- Prompty w `app/graph/prompts/*.md`, nie w kodzie.
- Writer nie wymyśla doświadczenia — tylko fakty z evidence.
- Testy unit nie wymagają żadnego klucza API (fake LLM).
- Komendy: `uv run pytest`, `uv run ruff check .`, `uv run mypy app kg mcp_servers`,
  `uv run python scripts/ingest.py`, `uv run python scripts/build_graph.py`,
  `uv run python evals/run_evals.py`, `uv run python evals/model_matrix.py --task <t> --models <...>`.
- Po każdym etapie: wpis w CHANGELOG.md i commit.
```

Opcjonalnie subagenci Claude Code w `.claude/agents/` (np. `test-writer`, `reviewer`, `eval-runner`).

---

## 14. Jak zacząć

1. Pusty katalog `offer-copilot/`, ten plik jako `docs/spec.md`.
2. 3–5 plików o sobie w `data/profile/` (CV, projekty, stack) + krótki `data/taxonomy/skills.yaml` (np. `k8s → Kubernetes`, `LangGraph → parent: LangChain`).
3. W Claude Code:
   > Przeczytaj `docs/spec.md`. Zrealizuj etap 0, potem zatrzymaj się i pokaż podsumowanie.
4. Dalej: „Zrealizuj etap N”.

Demo do rekrutacji: multi-agent na Claude, własne serwery MCP, hybrydowy RAG + GraphRAG z ablacją, warstwa modeli niezależna od dostawcy z optymalizacją kosztu per zadanie, human-in-the-loop, ewaluacje i CI.
