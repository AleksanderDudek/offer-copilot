# 011 — Next.js frontend: design

## Stack
Next.js (App Router) + React + TypeScript (strict), `output: "export"` with `trailingSlash` (every page is
`<page>/index.html`), plain CSS (one stylesheet with design tokens and print rules; no UI kit), `react-markdown`
for the CV preview (raw HTML is not rendered; link targets other than `http(s)` are dropped), `openapi-typescript`
+ `openapi-fetch` for the typed client, Vitest for logic, Playwright + `@axe-core/playwright` in a browser.
Versions are pinned in `web/package.json` and `pnpm-lock.yaml`.

## Pages (no dynamic segments: ids are query parameters, ADR 0009)
| Path | Content |
|---|---|
| `/` | Health hints (AC1), new-run form with estimate (AC2), the latest runs |
| `/run/?id=` | Timeline, cost, match, live draft, editor + decisions, result actions, print view (AC3–AC6) |
| `/history/` | All runs (AC7) |
| `/tracker/` | Applications and their status (AC7) |
| `/me/` | Profile documents, upload, delete, re-index progress (AC7) — not `/profile/`, an API path |
| `/dashboard/` | `GET /metrics/summary` (AC7) |
Page names never equal an API path, so the dev proxy and the production static mount cannot shadow the API.

## Code layout (`web/src/`)
- `api/schema.d.ts` — generated from `web/openapi.json` (`pnpm gen:api`); `web/openapi.json` is written by
  `scripts/export_openapi.py` from `create_app().openapi()`. `pnpm check:api` fails when either is stale.
- `lib/api.ts` — `openapi-fetch` client; adds `X-API-Key` from `localStorage` when set; turns error bodies into
  `ApiError(status, detail)` (the API's sentence); a 401 opens the key dialog and retries once.
- `lib/sse.ts` — server-sent events over `fetch` streaming (headers allowed, unlike `EventSource`): parses
  `id/event/data` frames, ignores comments, reconnects with `?after=<last seq>` after a drop (back-off 1–5 s) and
  stops when the server closes after a resting event.
- `lib/run.ts` — pure reducer: events → steps (state, runs, ms, cost), running cost, calls, guardrail events, live
  draft per `revision:attempt` (a new key or a writer `node_started` starts a fresh text).
- `components/` — `Timeline`, `MatchTable`, `DraftEditor` (markdown preview, word count, decisions), `TriageBar`,
  `EstimateBox`, `KeyDialog`, `StatusBadge` (icon + text + colour), `Markdown`.
- `app/` — the pages above; `layout.tsx` with the navigation, a skip link and the key dialog.

## Behaviour notes
- Decision waiting: `document.title` gets a `●` prefix and, after the user allowed it once (button on the run
  page), `new Notification(...)` fires; resuming clears both.
- After `awaiting_approval` / `done` / `error` the page reloads `GET /runs/{id}` and replaces any streamed text
  with the stored draft before the editor becomes editable (AC5).
- Print view: `@media print` shows only the CV preview; "Print / PDF" calls `window.print()`.
- Errors: every failed call shows `ApiError.detail` in a banner with the action the API names; network failures
  say "the API is not reachable".

## Serving
- `Settings.web_dir` (`WEB_DIR`, default `web/out`). When `<web_dir>/index.html` exists, `create_app` mounts
  `StaticFiles(web_dir, html=True)` at `/` after every API router (API routes always win) and `/` serves the
  export; otherwise `/` serves the bundled UI (`app/api/static/`) as before.
- Development: `pnpm dev` (port 3000) with `rewrites` to `http://127.0.0.1:8000` for the API paths; rewrites and
  the export are mutually exclusive, so `next.config.ts` sets `output: "export"` only for `next build`.
- Docker: a `node` build stage runs `pnpm build`; the Python image copies `web/out`.

## End-to-end tests
`scripts/e2e_server.py`: the real app on a separate database (`E2E_DATABASE_URL`, created and migrated, profile
example ingested and graph built with the rules extractor), MCP servers over stdio, every model task on the scripted
fake provider (`tests/fixtures/models.test.yaml` + `tests.graph_fakes.Script`), serving `web/out` on port 8765.
Playwright's `webServer` starts it; tests: full path with an edit → done → tracker; quick check → write the
application; axe on the main pages.

## Risks
- The fake script answers every offer the same way: the e2e test checks the flow, not the content.
- `fetch` streaming needs a modern browser (all evergreen browsers support it).
