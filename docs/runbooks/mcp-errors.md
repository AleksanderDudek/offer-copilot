# MCP errors

## Symptoms
- `GET /health` → `mcp`: a server with `ok: false`; the home page shows it as a hint.
- Runs fail in a node that reads data (offer analysis, matching) or the tracker does not update after an approval.
- Matching statuses all `missing`: the profile search answers nothing.

## Where to look
1. **Is the server up.** The API logs `log: mcp server unavailable` with `server` and `error` when it cannot open a
   session; it reconnects on the next call that needs the server. Over stdio (`setting: MCP_TRANSPORT`) the servers
   are child processes of the API; over HTTP they are their own services (`setting: MCP_PROFILE_KB_URL` and the
   others; `docker compose ps`).
2. **Which tool.** Every call is an `event: tool_called` with `server`, `tool`, `ms`, `ok` and, on failure, `error`;
   the server itself logs `log: tool call failed` with the same tool name. Arguments are summarised, never logged
   in full.
3. **Typical causes.**
   - `profile_kb` errors after a model or embeddings change: the knowledge base was built with another embeddings
     model; `GET /health` → `field: knowledge_base.reindex_needed`.
   - `offers.fetch_offer` refused: the domain is not in `setting: OFFERS_ALLOWED_DOMAINS`, or the page is larger
     than `setting: OFFERS_MAX_BYTES`.
   - HTTP transport 401: `setting: MCP_AUTH_TOKEN` differs between the API and the server.
   - `tracker` write refused after approval: the server's `log: tool call failed` line names the reason (a
     database error, or the legacy ATS adapter at `setting: LEGACY_ATS_SOAP_URL` being down).
   - `log: cache version check failed` (every few seconds): the profile cache's watcher cannot reach the database to
     see whether the profile changed; it tries again on the next tick, and a database outage shows elsewhere too.

## Fixes
- Restart the failed server (HTTP: `docker compose restart mcp-profile-kb`; stdio: restart the API).
- Rebuild the knowledge base after an embeddings change: the profile page's re-index, or
  `uv run python scripts/build_graph.py`.
- Add the domain to `OFFERS_ALLOWED_DOMAINS` only after checking it serves the offer itself (SSRF rules).
