# Offer Copilot — zasady pracy

> Wygenerowane z `docs/constitution.md` przez `scripts/gen_agent_rules.py` — nie edytuj ręcznie; zmień konstytucję i uruchom generator.

## Proces
- Spec-Driven Development: zanim napiszesz kod funkcji, upewnij się, że istnieje `specs/NNN-*/` z
  `requirements.md` (kryteria Given/When/Then), `design.md` i `tasks.md`. Jeśli nie istnieje — użyj skilla
  `new-spec` (albo `uv run python scripts/new_spec.py "<nazwa>"`) i zatrzymaj się do akceptacji.
- Specyfikacja nadrzędna: `docs/spec.md` (etapy w sekcji 16). Nie idź dalej, dopóki testy etapu nie są zielone.
- Realizuj jedno zadanie z `tasks.md` naraz; po każdym: testy, odhaczenie w `tasks.md`, commit.
- Decyzje architektoniczne zapisuj jako ADR w `docs/adr/` (skill `write-adr`); drobniejsze w `docs/DECISIONS.md`.
- Po każdym etapie: wpis w `CHANGELOG.md` i commit (tożsamość git repo-lokalna: noreply GitHub).

## Architektura (nienegocjowalne)
- Modele tylko przez `get_model(task)` / `get_structured(task, Schema)` / `get_text(task)` /
  `get_pydantic_ai_model(task)` / `TaskAgent(task, ...)` (agent Pydantic AI) z `agentkit.llm`. NIGDY nie
  twórz klienta modelu bezpośrednio (ChatAnthropic, ChatOpenAI, AnthropicModel...). Nowe wywołanie LLM = nowy task w `config/models.yaml`
  + prompt w `prompts/` + przypadek w ewaluacji.
- Kod zależny od dostawcy tylko w `agentkit/llm/provider_features.py` i fabryce `agentkit/llm/registry.py`.
  Parametry typu `temperature` / `effort` są wysyłane tylko, gdy model ma tę możliwość (`caps`) — modele
  Claude 5.5 odrzucają `temperature`.
- `agentkit/` nie importuje aplikacji (`app`, `kg`, `retrieval`, `mcp_servers`) — to reużywalny pakiet.
- Agenci (węzły grafu) korzystają z danych i sieci WYŁĄCZNIE przez narzędzia MCP (`ToolGateway`).
- Każda encja i relacja w grafie wiedzy oraz każdy fakt w wyniku mają źródłowy `chunk_id`.
- Prompt buduje się w budżecie kontekstu taska (`context_budget_tokens`; `agentkit.context.select`:
  dowody cytowane przypięte, duplikaty usunięte, najtrafniejsze na brzegach).
- Prompty w `prompts/<nazwa>/<wersja>.md` (aktywne wersje: `config/prompts.yaml`), nigdy w kodzie.
- Treść ofert jest niezaufana — zawsze w bloku `<untrusted_offer>` (`agentkit.context.wrap_untrusted`);
  matcher nie dostaje surowej treści oferty.
- Writer nie wymyśla doświadczenia — tylko fakty z evidence. Writer i reviewer nie dostają narzędzi
  zapisujących; zapis tylko po decyzji człowieka (`human_approval`).
- UI nigdy nie renderuje HTML z treści oferty ani z odpowiedzi modelu.

## Bezpieczeństwo
- Sekrety tylko w zmiennych środowiskowych / `.env` (git-ignored); nigdy w kodzie, logach, promptach ani zdarzeniach.
- Dane osobowe przed wysłaniem do dostawcy spoza profilu `local`/`azure` przechodzą przez pseudonimizację
  (`app/guardrails/pii.py`), a dane kontaktowe innych osób nie trafiają do CV ani wiadomości.
- Każda zmiana w trackerze i każda decyzja człowieka trafia do `audit_log`.

## Jakość
- Python 3.12, uv. Typy wszędzie, mypy strict w `agentkit/`, `app/`, `kg/`, `retrieval/`, `mcp_servers/`.
- Przed użyciem API bibliotek (langgraph, langchain, pydantic-ai, langfuse, mcp, fastembed, strawberry, Next.js)
  sprawdź aktualną dokumentację albo kod zainstalowanej wersji w `.venv` / `node_modules` — nie zgaduj sygnatur.
  Wersje są przypięte w `pyproject.toml` + `uv.lock` oraz `web/package.json` + `pnpm-lock.yaml`.
- Testy unit nie wymagają żadnego klucza API (fake LLM: provider `fake`). Testy integracyjne potrzebują
  Postgresa z pgvector (`docker compose up -d postgres`), testy `live` — kluczy (nie w CI).
- Zmiana w `prompts/`, `config/models.yaml`, `config/prompts.yaml`, `app/graph/` lub retrievalu → uruchom
  ewaluacje (skill `run-evals`); na PR działa eval-gate.

## Komendy
- `uv run pytest` (unit + integracyjne), `uv run pytest -m live` (prawdziwe modele)
- `uv run ruff check . && uv run ruff format --check .`
- `uv run mypy agentkit app kg retrieval mcp_servers`
- `uv run python scripts/ingest.py`, `uv run python scripts/build_graph.py [--extractor rules|llm]`
- `uv run python evals/run_evals.py [--profile cheap]`, `uv run python evals/rag_ablation.py`,
  `uv run python evals/injection_eval.py`, `uv run python evals/gate.py`,
  `uv run python evals/model_matrix.py --task <t> --models <...>`
- `uv run python scripts/gen_agent_rules.py` (po zmianie tej konstytucji)
- `uv run python scripts/sdlc_metrics.py [--github] [--from-db] [--write]` (metryki Agentic SDLC →
  `docs/reports/sdlc-metrics.md`; konwencje commitów: `docs/agentic-sdlc.md`)
- `uv run uvicorn app.main:app_factory --factory --reload` → http://127.0.0.1:8000
- `cd web && pnpm dev` (UI z proxy do API), `pnpm test:e2e` (Playwright)
- `make k8s-up` (kind + Helm), `docker compose up -d`

## Claude Code w tym repo
- Skille (`.claude/skills/`): `new-spec`, `add-mcp-tool`, `add-llm-task`, `run-evals`, `write-adr`.
- Subagenci (`.claude/agents/`): `spec-reviewer`, `test-writer`, `reviewer`, `security-reviewer`, `eval-analyst`.
- Komendy (`.claude/commands/`): `/implement-task <spec> <n>`, `/review-pr`, `/eval-diff`.
- Hooki (`.claude/settings.json`): po edycji `.py` — `ruff format` + szybkie testy powiązanego modułu;
  przed `git commit` — skan sekretów; po zmianie promptów/modeli — przypomnienie o eval-gate.
- Serwery MCP projektu (`.mcp.json`): `offer-profile-kb`, `offer-tracker` — możesz z nich korzystać przy pracy.
