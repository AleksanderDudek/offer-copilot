# Offer Copilot — web UI

Next.js (App Router, static export) + TypeScript. Specification: `specs/011-next-js-frontend/`; decision: ADR 0009.

```bash
pnpm install
pnpm dev            # http://localhost:3000, API calls proxied to http://127.0.0.1:8000 (API_ORIGIN)
pnpm build          # static export in out/ — the API serves it at / (WEB_DIR)
pnpm lint && pnpm typecheck && pnpm test
pnpm gen:api        # src/api/schema.d.ts from openapi.json (`uv run python scripts/export_openapi.py` first)
pnpm check:api      # fails when the generated types are out of date
pnpm test:e2e       # Playwright against scripts/e2e_server.py (fake models)
```

- `src/lib/api.ts` — typed client (`openapi-fetch`), `X-API-Key` from this browser's storage, the API's error sentence.
- `src/lib/sse.ts` — run events over `fetch` streaming; resumes after the last stored event.
- `src/lib/run.ts` — events folded into what the run page shows.
- Offer text and model output are rendered as text; markdown without raw HTML, links only `http(s)`.
