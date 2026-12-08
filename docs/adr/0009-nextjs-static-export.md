---
status: accepted
date: 2026-12-08
---

# 0009 — Next.js frontend as a static export served by FastAPI

## Context and problem statement
Spec §9.3 asks for a Next.js + TypeScript UI. The app needs no server-side rendering: everything comes from the API, often streamed over SSE.

## Decision drivers
- one origin (no CORS, simple auth)
- one container image
- fast local dev

## Considered options
1. Next.js server (Node) next to the API
2. Static export (`output: 'export'`) copied into the API image

## Decision outcome
Chosen: **static export**. `web/` builds to static files that FastAPI serves at `/`. In development `pnpm dev` runs Next.js with a proxy to the API. Routes use query parameters (`/run?id=…`) instead of dynamic segments.

### Consequences
- Bad / trade-off: No SSR/ISR (not needed); Next.js middleware unavailable.

## Links
- docs/spec.md §9.3 · `specs/011-next-js-frontend/` · `web/` (`next.config.ts`: export for builds, rewrites in dev) · `app/api/routes/system.py` + `app/main.py` (`WEB_DIR` mount, bundled fallback) · `Dockerfile` (`web` stage) · `scripts/e2e_server.py`, `web/e2e/`
