# 011 — Next.js frontend: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §9.3, §9.4, stage 12; ADR 0009  ·  **Owner:** maintainer
(accepted autonomously, see specs/001)

## Problem
The bundled UI (`app/api/static/`, one HTML page and 400 lines of script) covers the critical path but has no
pages: no history to come back to, no tracker, profile or dashboard views, no API-key support, no print view, and
no tests in a browser. Spec §9.3 asks for a Next.js + TypeScript UI with a client typed from OpenAPI, and §9.4 for
the user to see at every moment what is happening, what it costs and what they can do next.

## User stories
- As a candidate, I want to paste an offer (URL, text or file), choose a quick check or a full application, and see
  the expected cost before I start.
- As a candidate, I want to follow a run step by step with its running cost, watch the draft being written, and
  decide (write / skip at triage; approve / revise / reject at approval) when it asks me — also after I come back.
- As a candidate, I want to keep my profile, my applications and my past runs in the app, and print the CV.
- As the operator, I want a dashboard of cost, latency, SLOs, alerts and eval results.
- As a keyboard or screen-reader user, I want every action reachable and every status readable without colour.

## Acceptance criteria
- **AC1 (first run)** — Given `/health` reports no profile documents or a model provider without a key, when the
  home page opens, then it shows what to do (upload a CV on the profile page / set the key or pick the `local`
  profile) instead of an empty form; with the demo profile the form works at once.
- **AC2 (start)** — Given the home page, when the user enters a URL, pasted text or a file (uploaded through
  `POST /uploads`), picks quick or full, and a model profile (optionally per-task overrides in an advanced section),
  then the estimate (`POST /runs/estimate`: expected cost low–high and time) updates for that choice, and Start
  creates the run and opens `/run/?id=<run_id>`. An invalid choice shows the API's sentence next to the form.
- **AC3 (follow)** — Given a running run, then the run page shows the steps (started / finished / failed, time,
  cost), the running cost, tool and model calls, guardrail events and the trace link, announced through an
  `aria-live` region; the live draft (`draft_delta`) fills the editor read-only while the writer writes; events are
  read over `fetch` streaming (so an API key header can be sent) and the stream resumes after the last seq when it
  drops.
- **AC4 (match)** — Given a match report, then each requirement shows its status as icon + text + colour, score,
  rationale, the cited evidence (expandable: document, heading, text) and, for transferable matches, the graph path.
- **AC5 (decide)** — Given `awaiting_triage`, then "Write the application" and "Skip" resume the run (`draft` /
  `stop`); given `awaiting_approval`, then the editor (markdown with live preview, message word count against 120)
  is editable and Approve (with edits), Request changes (with feedback, while revisions are left) and Reject resume
  it; the page title and a browser notification (if allowed) say that a decision is waiting. A streamed draft is
  always replaced by the stored one before the user can approve.
- **AC6 (result and errors)** — Given `done`, then the user can copy the message, download the CV (`.md`), open a
  print view of the CV (print / save as PDF) and follow the link to the tracker entry; given `error`, then the
  message is the API's sentence with Retry (from the last checkpoint), never a stack trace.
- **AC7 (pages)** — History lists past runs (status, mode, title, score, cost) linking to their run page; the
  tracker lists applications and changes a status (`PATCH /applications/{id}`); the profile page lists documents,
  uploads (replace on demand), deletes a document or the whole profile (with confirmation) and shows re-index
  progress; the dashboard shows `GET /metrics/summary` (per task × model cost and latency, rates, SLOs, alerts,
  latest evals).
- **AC8 (access)** — Given API keys are configured, when a request answers 401, then the UI asks for a key (stored
  in the browser's `localStorage`, sent as `X-API-Key`, removable) and retries; in local mode nothing is asked.
- **AC9 (safety and a11y)** — Offer text and model output are rendered as text (markdown through a renderer with
  raw HTML disabled; links only `http(s)`); every control is reachable by keyboard with a visible focus; contrast
  meets WCAG AA; an automated axe check of the main pages finds no serious or critical violations.
- **AC10 (delivery)** — `pnpm build` produces a static export that FastAPI serves at `/` (one origin, one image,
  `WEB_DIR`); without a build the bundled UI is served as before; the API types are generated from the app's
  OpenAPI document and a check fails when they are out of date; a Playwright test on the fake provider runs paste
  text → approval with an edit → done → the entry in the tracker, and quick check → write the application.

## Out of scope
- Server-side rendering, Next.js middleware (static export, ADR 0009).
- Accounts and login screens (API keys are an operator setting; OIDC later behind `Authenticator`).
- GraphQL in the UI (REST + SSE, ADR 0010).

## Constitution check
- [x] LLM calls only through `agentkit.llm` with a named task — the UI calls none
- [x] Data and network access only through MCP tools — the UI talks only to the API
- [x] Provenance (`chunk_id`) for every fact the feature produces — evidence shown with its source
- [x] Untrusted input isolated; the UI never renders HTML from offers or model output (AC9)
- [x] Testable without API keys (Playwright on the fake provider)
