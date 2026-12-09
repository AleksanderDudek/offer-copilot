# Architecture Decision Records

MADR format ([template](0000-template.md)); create one with `uv run python scripts/new_spec.py --adr "Title"`
or the `write-adr` skill. Smaller decisions are logged in [`../DECISIONS.md`](../DECISIONS.md).

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-mcp-only-data-access.md) | Agents reach data and the network only through MCP tools | accepted |
| [0002](0002-model-router-per-task.md) | One provider-agnostic model router; every LLM call names a task | accepted |
| [0003](0003-postgres-for-everything.md) | PostgreSQL for vectors, full text, the knowledge graph and checkpoints | accepted |
| [0004](0004-provenance-constraint.md) | Provenance is enforced by the database | accepted |
| [0005](0005-agentkit-standalone.md) | `agentkit` is a standalone, reusable package | accepted |
| [0006](0006-document-parsers.md) | Light document parsers by default; docling and Azure Document Intelligence optional | accepted |
| [0007](0007-pii-pseudonymisation.md) | Reversible PII pseudonymisation before cloud model calls | accepted |
| [0008](0008-tracing.md) | Vendor-neutral tracing: `Tracer` interface, Langfuse and OTLP exporters | accepted |
| [0009](0009-nextjs-static-export.md) | Next.js frontend as a static export served by FastAPI | accepted |
| [0010](0010-rest-and-graphql.md) | REST for the UI and simple clients, GraphQL for integrations | accepted |
| [0011](0011-pydantic-ai-offer-analyst.md) | Pydantic AI for offer extraction | accepted |
| [0012](0012-quick-check-mode.md) | Quick check = triage interrupt after matching, in the same run | accepted |
| [0013](0013-parallel-matching-batches.md) | Matching assessment in parallel batches inside the node | accepted |
| [0014](0014-cache-in-mcp-servers.md) | Server-side caching in MCP servers, keys include the index version | accepted |
| [0015](0015-synthetic-golden-set.md) | Golden set: synthetic offers in the style of real ones | accepted |
| [0016](0016-legacy-ats-adapter.md) | Legacy ATS behind an MCP adapter: anti-corruption layer, retry + breaker, export fallback | accepted |
| [0017](0017-candidate-only-scope.md) | The tool serves the candidate's own job search, not recruiters (AI Act Annex III 4(a)) | accepted |
| [0018](0018-kubernetes-deployment.md) | Kubernetes deployment: GKE Autopilot, one API replica, stateless MCP, secrets by reference | accepted |
| [0019](0019-azure-adapters.md) | Azure adapters behind the existing seams; Postgres stays the system of record, AI Search a synced copy | accepted |
| [0020](0020-sdlc-metrics-from-the-repository.md) | SDLC metrics from the repository and Postgres; GitHub optional, Langfuse not a source | accepted |
