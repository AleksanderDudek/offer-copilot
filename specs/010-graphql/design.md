# 010 — GraphQL: design

## Layout
`app/graphql/` — `types.py` (Strawberry types built from the service dicts), `loaders.py` (DataLoaders),
`context.py` (per-request context, error policy, write charge), `schema.py` (Query / Mutation / Subscription,
extensions), `router.py` (`GraphQLRouter` subclass, context getter, WebSocket auth).
Mounted at `/graphql` in `create_app`. Resolvers call `app/services/` only — the same `RunManager`,
`ApplicationService` and `check_model_choice` as REST — so validation, audit and errors cannot drift.

## Types
- `Run`: scalars from `RunManager.get` (status, mode, input, timestamps, `next`, decision …) plus `offer: Offer`,
  `match: Match`, `draft: Draft`, `review: Review`, `usage: Usage`, `evidence: [Evidence]`, `awaiting: JSON`.
- `Match.requirements: [RequirementMatch]`; `RequirementMatch.evidence` resolves `evidence_chunk_ids` against the
  run's evidence (already in memory: no query), `path: GraphPath` (`nodes`, `relations`, `rendered`).
- `RunSummary` (list rows) with `detail: Run` through the run DataLoader; `Application` with `run: RunSummary`.
- Free-form parts with no fixed shape (`awaiting`, salary ranges, usage breakdowns, event data) are `JSON` scalars.
- Field names are camelCase (Strawberry default); values are the REST values (`status: "awaiting_approval"`,
  event `type: "draft_delta"`); enum-like inputs (`action`, `status`, `mode`) are strings checked by the REST
  request models (`RunRequest`, `ResumeRequest`, `StatusUpdate`), so the messages are the REST messages.
- Mutation results are nullable: when one mutation of a request fails, the others' results are still returned.

## DataLoaders (one set per operation, in the context)
- `run_detail`: keys = run ids → `RunManager.get` for each, concurrently through four slots shared by the process
  (the database pool of 10 also serves running graphs); missing → `None`; a failing run fails only its own key.
  Each batch first bills `ceil(n / 10)` reads to the caller.
- `run_summary`: keys = run ids → one `SELECT … WHERE id = ANY(%s)` (`RunManager.summaries`).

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
- The WebSocket carries subscriptions only (`Schema.stream`), each charged one read in `runEvents`; queries and
  mutations go over HTTP (`Schema.execute`), POST only (`allow_queries_via_get=False`).

## Safety
`QueryDepthLimiter(10)` (the deepest valid query today is 6 as the limiter counts; introspection fields are not
counted), `MaxAliasesLimiter(15)`, `MaxTokensLimiter(2000)` — passed as factories, fresh per operation —
`MaskErrors` (service errors are shown, everything else masked; only masked errors are logged), `AddValidationRules([NoSchemaIntrospectionCustomRule])` when
introspection is off (default: off with API keys), `graphql_ide="graphiql"` only in local mode, every operation over GET
refused, multipart uploads off (Strawberry default). Request bodies are capped by `BodyLimit` like every POST.
WebSocket: only `graphql-transport-ws`, `connection_init` within 5 s, at most 10 subscriptions per connection,
frames up to 1 MiB (`--ws-max-size` in the image); Strawberry also refuses cross-origin handshakes (no
`allowed_origins`, close 1008). Every response carries `X-Frame-Options: DENY`, `frame-ancestors 'none'`,
`nosniff` and `Referrer-Policy: same-origin` (`app/api/headers.py`).

## Errors
`ServiceError` subclasses → `GraphQLError(message, extensions={"code": …})`: 404 `NOT_FOUND`, 409 `CONFLICT`, 502
`UPSTREAM_ERROR`, other `INVALID_INPUT` (also the request models' validation: field and reason, never the value;
a validation error raised later inside a service is internal: masked and logged);
`ConfigError` → `CONFIG_ERROR`; a spent write budget → `RATE_LIMITED`. Over HTTP an unauthenticated request is a
401 response (the REST handler), not a GraphQL error; over a WebSocket the connection is closed with 4403.

## Risks (after review)
- An unauthenticated WebSocket stays open until `connection_init` (5 s) and is not counted per address; a cap on
  concurrent sockets per address belongs in the ingress (Helm values), not in the app.
- Errors before execution (a variable of the wrong type, an operation type the transport refuses) carry no
  `extensions.code`; their message is graphql-core's.
