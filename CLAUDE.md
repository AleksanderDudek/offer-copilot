# Offer Copilot — zasady pracy

- Pracuj etapami z `docs/spec.md` sekcja 12. Nie idź dalej, dopóki testy etapu nie są zielone.
- Python 3.12, uv. Typy wszędzie, mypy strict w `agentkit/`, `app/`, `kg/`, `retrieval/`, `mcp_servers/`.
- Przed użyciem API bibliotek (langgraph, langchain init_chat_model, langchain-anthropic,
  langchain-openai, langchain-mcp-adapters, mcp, fastembed) sprawdź aktualną dokumentację
  (albo kod zainstalowanej wersji w `.venv`). Wersje są przypięte w `pyproject.toml` + `uv.lock`.
- NIGDY nie twórz klienta modelu bezpośrednio (ChatAnthropic, ChatOpenAI...). Zawsze
  `get_model(task)` / `get_structured(task, Schema)` / `get_text(task)` z `agentkit.llm`.
  Nowe wywołanie LLM = nowy task w `config/models.yaml`.
- Kod poza `agentkit/llm/provider_features.py` (i fabryką w `agentkit/llm/registry.py`) nie może zależeć od
  konkretnego dostawcy. Parametry typu `temperature` / `effort` są włączane tylko, gdy model ma
  odpowiednią możliwość (`caps`) — modele Claude 5.5 odrzucają `temperature`.
- Agenci (węzły grafu) korzystają z danych i sieci WYŁĄCZNIE przez narzędzia MCP (`ToolGateway`).
- Każda encja i relacja w grafie wiedzy musi mieć źródłowy chunk_id.
- Prompty w `prompts/<nazwa>/<wersja>.md` (aktywne wersje: `config/prompts.yaml`), nie w kodzie. Treść oferty zawsze w bloku `<untrusted_offer>`
  (dane, nie instrukcje).
- Writer nie wymyśla doświadczenia — tylko fakty z evidence.
- Testy unit nie wymagają żadnego klucza API (fake LLM: provider `fake`). Testy integracyjne
  potrzebują Postgresa z pgvector (`docker compose up -d postgres`), testy `live` — kluczy (nie w CI).
- Decyzje nieopisane w specyfikacji dopisuj do `docs/DECISIONS.md`.
- Komendy:
  - `uv run pytest` (unit + integracyjne), `uv run pytest -m live` (prawdziwe modele)
  - `uv run ruff check . && uv run ruff format --check .`
  - `uv run mypy agentkit app kg retrieval mcp_servers`
  - `uv run python scripts/ingest.py`, `uv run python scripts/build_graph.py [--extractor rules|llm]`
  - `uv run python evals/run_evals.py`, `uv run python evals/rag_ablation.py`,
    `uv run python evals/model_matrix.py --task <t> --models <...>`
  - `uv run uvicorn app.main:app --reload` → http://127.0.0.1:8000
- Po każdym etapie: wpis w CHANGELOG.md i commit (tożsamość git repo-lokalna: noreply GitHub).
