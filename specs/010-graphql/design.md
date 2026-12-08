# 010 — GraphQL: design

## Layout
`app/graphql/` — `types.py` (Strawberry types built from the service dicts), `loaders.py` (DataLoaders),
`schema.py` (Query / Mutation / Subscription, extensions), `router.py` (`GraphQLRouter` subclass, context, auth).
Mounted at `/graphql` in `create_app`. Resolvers call `app/services/` only — the same `RunManager`,
`ApplicationService` and `check_model_choice` as REST — so validation, audit and errors cannot drift.

## Types
- `Run`: scalars from `RunManager.get` (status, mode, input, timestamps, `next`, decision …) plus `offer: Offer`,
  `match: Match`, `draft: Draft`, `review: Review`, `usage: Usage`, `evidence: [Evidence]`, `awaiting: JSON`.
- `Match.requirements: [RequirementMatch]`; `RequirementMatch.evidence` resolves `evidence_chunk_ids` against the
  run's evidence (already in memory: no query), `path: GraphPath` (`nodes`, `relations`, `rendered`).
- `RunSummary` (list rows) with `detail: Run` through the run DataLoader; `Application` with `run: RunSummary`.
- Free-form parts with no fixed shape (`awaiting`, salary ranges, usage breakdowns, event data) are `JSON` scalars.
- Field names are camelCase (Strawberry default); values are the REST values.

## DataLoaders (one set per request, in the context)
- `run_detail`: keys = run ids → `RunManager.get` for each, concurrently (bounded at 8); missing → `None`.
- `run_summary`: keys = run ids → one `SELECT … WHERE id = ANY(%s)`.

## Auth and limits
- `app/api/deps.check_access(conn, write)` — the body of today's `guard`, taking any `HTTPConnection` and an explicit
  `write` flag; `guard` calls it with `write = method not in SAFE_METHODS`.
- HTTP: the context getter runs `check_access(request, write=False)` (authentication + read limit); every mutation
  resolver calls `charge_write(info)` (write limit). Local mode already applies the same-origin check to POSTs.
- WebSocket: `LocalAuthenticator` treats a WebSocket handshake like a write (same-origin check: cross-site
  WebSocket hijacking would otherwise let any page read a run's live draft). In API-key mode the key comes from the
  handshake headers or from the `connection_init` payload (`Authorization` / `X-API-Key`), checked in
  `on_ws_connect`; failures there are counted like failed HTTP attempts.
- `current_principal` is set from the authenticated principal, so tracker and audit rows carry it as over REST.

## Safety
`QueryDepthLimiter(10)`, `MaxAliasesLimiter(15)`, `MaxTokensLimiter(2000)`, `MaskErrors` (service errors are
shown, everything else masked), `AddValidationRules([NoSchemaIntrospectionCustomRule])` when
`GRAPHQL_INTROSPECTION=false`, `graphql_ide="graphiql"` only in local mode, mutations over GET refused (Strawberry
default), multipart uploads off (Strawberry default). Request bodies are capped by `BodyLimit` like every POST.

## Errors
`ServiceError` subclasses → `GraphQLError(message, extensions={"code": …})`; `ConfigError` → `CONFIG_ERROR`.
