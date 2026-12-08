# 014 — Kubernetes and Terraform: design

## Context
`docker-compose.yml` runs one image with different commands: a bootstrap job (migrations, profile ingest, graph),
three MCP servers on streamable HTTP with a shared bearer token and a Host allowlist, the API (which also serves
the static web UI), Valkey for rate-limit counters (reachable from the API only) and pgvector. Files are shared
through volumes: the API writes profile documents (`data/profile`) and offer uploads (`data/uploads`), mcp-offers
reads the uploads; the embedding model is downloaded into `/models`. The API applies migrations at start
(`APPLY_MIGRATIONS`), re-indexes the profile in process when documents change and on `POST
/admin/rebuild-index`, and sweeps retention itself. `/healthz` is public (liveness); `/health` needs a key. The
load test's finding F1: one API process per database (live events do not fan out across processes, and a run has
no owner with a heartbeat, so a second process could resume another's run).

## Approach

```mermaid
flowchart LR
  ing[Ingress] --> api[API Deployment<br/>1 replica, Recreate]
  api --> offers[mcp-offers<br/>HPA ≥2]
  api --> kb[mcp-profile-kb<br/>HPA ≥2]
  api --> tr[mcp-tracker<br/>HPA ≥2]
  api --> redis[(Valkey)]
  api & offers & kb & tr --> db[(Postgres + pgvector<br/>kind: StatefulSet · GKE: Cloud SQL)]
  api -- rw --> files[(profile + uploads<br/>kind: PVC · GKE: GCS FUSE)]
  offers -- ro uploads --> files
  migrate[[init container: migrate]] --> db
  index[[hook: index]] -- POST /admin/rebuild-index --> api
  evals[[CronJob: golden smoke]] --> evaldb[(eval database)]
  eso[[External Secrets Operator]] -- SecretStore --> sm[(GCP Secret Manager)]
```

### Chart `deploy/helm/offer-copilot`
- `templates/api.yaml` — Deployment (1 replica, `Recreate`; `fail` naming F1 when `api.replicaCount` > 1), Service.
  An init container runs `scripts/migrate.py` (advisory-locked, idempotent) with `DATABASE_URL` only; the API
  container then starts with `APPLY_MIGRATIONS=false`, and so does every MCP container (their database helper
  otherwise applies migrations on the first tool call). Env: non-secret settings from values
  (`MCP_TRANSPORT=streamable_http`, the three Service URLs, `REDIS_URL`, `LOG_JSON`, `MODEL_PROFILE` …), secrets
  by `secretKeyRef` (`DATABASE_URL`, `MCP_AUTH_TOKEN`, `API_KEYS`, `ADMIN_TOKEN`; provider keys `optional: true`),
  `FORWARDED_ALLOW_IPS` from `api.forwardedAllowIps` (uvicorn trusts `X-Forwarded-For` only from these addresses, so
  rate limits key on the real client). Probes: liveness `/healthz`, readiness `/readyz`, a startup probe for the
  first start (embedding model download, unless the image has it).
- `templates/mcp.yaml` — one Deployment, Service, HPA (CPU, min 2) and PDB (`minAvailable: 1`) per entry of
  `mcp.servers` (offers 8101, profileKb 8102, tracker 8103). Command as in compose. `MCP_ALLOWED_HOSTS`: the
  Service's short name and FQDN with any port. Secrets: `DATABASE_URL`, `MCP_AUTH_TOKEN` only. Probes: TCP.
  The servers run the streamable HTTP transport stateless (`stateless_http=True` in
  `mcp_servers/common.py::http_app`): the gateway keeps one long-lived client session per server, and a Service
  sends its connections to any replica, so a session id issued by one replica would be unknown to the next (the
  server answers 404). The servers use no session state (no notifications, sampling or elicitation; the trace
  context travels in each request's `_meta`). The HPA's minimum of 2 is for availability: the API is one client,
  and a Service balances connections, not requests, so reused connections would pin its calls to the replicas it
  first reached. The gateway's HTTP client (`httpx_client_factory` of the adapter's connection) keeps no idle
  connection: each call opens one, which costs far less inside the cluster than the call itself. (httpx's default
  5-second idle expiry is not enough: under steady load a connection never idles.) Recorded in
  `docs/mcp-standards.md`.
- `templates/redis.yaml` — Valkey Deployment + Service, no persistence (`--save ""`), `/data` on an emptyDir.
- `templates/postgres.yaml` — when `postgresql.enabled` (kind): pgvector StatefulSet with a PVC, `PGDATA` in a
  subdirectory of the mount (initdb refuses a non-empty directory, and a fresh volume can hold `lost+found`),
  `/var/run/postgresql` and `/tmp` on emptyDirs, password from the Secret.
- `templates/networkpolicy.yaml` — default deny ingress for every pod with the chart's labels; allow
  api → mcp-* (their ports), api → redis, app pods and jobs → postgres, any → api:8000 (the Ingress controller).
  Egress is left open: the API calls model providers and mcp-offers fetches offers from the internet, and plain
  NetworkPolicy cannot name FQDNs (stated in docs/deploy.md as a residual; Cilium/GKE FQDN policies are the fix).
- `templates/job-index.yaml` — index (`post-install,post-upgrade`: a small Python client in the image,
  `scripts/k8s_index.py`, calls `POST /admin/rebuild-index?extractor=<index.extractor>` with `ADMIN_TOKEN` and polls
  `GET` until `done` or `error`, with a deadline), with `backoffLimit`, `activeDeadlineSeconds`,
  `ttlSecondsAfterFinished` and hook delete policy `before-hook-creation`. `index.extractor` defaults to `rules`, so
  an upgrade costs nothing; `auto` or `llm` is the operator's choice. The rebuild's progress lives in the API
  process, so the client retries a refused or reset connection, and when the status turns `idle` after it started
  (the API restarted) it starts the rebuild again, up to a small limit. With `--wait`, Helm runs post-install hooks
  after the release's resources are ready, so the API is up when it starts. `activeDeadlineSeconds` and the
  pipeline's `helm --timeout` leave room for a first start that downloads the embedding model.
- `templates/cronjob-evals.yaml` — when `evals.enabled`: nightly, `concurrencyPolicy: Forbid`; runs migrate, ingest of
  the demo profile, the rules graph and `evals/run_evals.py --only <id> … --profile cheap --max-cost <cap>`, the ids
  from `evals.only` (default: the `where["meta.only"]` list of `evals/baseline/golden-smoke.json`, the same three
  cases eval-gate runs, checked by a test). The pod's `DATABASE_URL` comes from the Secret's `EVAL_DATABASE_URL`
  key (its own database; the pod never sees the user's), `MCP_TRANSPORT=stdio` (the servers run inside the pod,
  against the same database), `EVAL_RESULTS_DIR` on an emptyDir; the summary goes to the log.
- `templates/configmap.yaml` — `files/config/*.yaml` (copies of `config/*.yaml`, kept in step by
  `scripts/sync_chart_config.py --check`), mounted file by file over `/app/config/`; `config.overrides.<file>`
  replaces one file for one deployment. Pod templates carry `checksum/config`.
- `templates/externalsecret.yaml` — when `externalSecrets.enabled`: a namespaced `SecretStore` (provider GCP Secret
  Manager, project from values, authentication through Workload Identity as the chart's ServiceAccount) and an
  `ExternalSecret` (external-secrets.io/v1) that writes the Secret `secrets.existingSecret`, each key from the
  Secret Manager secret `<externalSecrets.prefix><KEY>`. The keys are listed once in `externalSecrets.keys`; the
  Terraform module's `secret_keys` default must equal that list (test). The External Secrets Operator itself is a
  prerequisite installed by the operator (docs/deploy.md), not part of this chart.
- `templates/ingress.yaml` (optional, class/host/TLS from values), `serviceaccount.yaml` (one ServiceAccount for the
  app, `automountServiceAccountToken: false`, Workload Identity annotation from values), `NOTES.txt`.
- Pod security in `_helpers.tpl` (one definition used by every pod): `runAsNonRoot`, `runAsUser`/`fsGroup` per
  image (app 1000, Valkey 999, Postgres 999), `seccompProfile: RuntimeDefault`; container: `readOnlyRootFilesystem`,
  `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`; `/tmp` emptyDir everywhere. Where embeddings are
  computed (API, profile-kb, evals): `HF_HOME=/models/hf` and, unless `embeddings.preloaded`, `/models` on a
  size-limited emptyDir (`FASTEMBED_CACHE_DIR=/models` is set by the image). With `embeddings.preloaded: true` the
  image built with `--build-arg PRELOAD_EMBEDDINGS=1` already has the model in `/opt/models` and the chart points
  `FASTEMBED_CACHE_DIR` there, read-only.
- Files: `persistence.mode: pvc` (one PVC; on a single-node cluster such as kind an RWO class is enough, on several
  nodes use an RWX class) or `gcsfuse` (GKE: two inline CSI volumes of one bucket, `only-dir=profile` and
  `only-dir=uploads`, `uid=1000,gid=1000` in the mount options so the non-root app can write, pod annotation
  `gke-gcsfuse/volumes: "true"`). API mounts both read-write; mcp-offers mounts uploads read-only.

### Values files
- `values.yaml` — safe defaults: no Secret values, `secrets.existingSecret: offer-copilot`, Postgres off, Valkey on,
  Ingress off, evals off. `API_KEYS` is a required Secret key: behind an Ingress no request is local, so the API
  without keys would refuse everything.
- `values-kind.yaml` — image `offer-copilot:dev`, `pullPolicy: Never`, Postgres on, small resources, PVC mode.
- `values-gke.yaml` — Artifact Registry image (tag set by the pipeline), GCS FUSE, Workload Identity annotation,
  Cloud SQL private IP in `DATABASE_URL` (from Secret Manager through ExternalSecret), Ingress (GKE class, the
  global static address Terraform reserves) with a `ManagedCertificate`, and a `BackendConfig` on the API Service
  with a long `timeoutSec` (the default 30 s would cut the run event stream and GraphQL WebSockets).
  `api.forwardedAllowIps`: Google's front-end ranges `130.211.0.0/22`, `35.191.0.0/16` and the static address (the
  load balancer appends both the client and its own address to `X-Forwarded-For`). The project-specific values in
  this file are documentation examples (`example-project`, `copilot.example.com`, `203.0.113.10`) that pass schema
  validation; the Terraform module's `helm_values` output holds the real ones, and the pipeline passes it after
  `values-gke.yaml` (one GitHub variable, `HELM_VALUES_GKE`).

### API change: `/readyz`
`GET /readyz` on the public router: `SELECT 1` on the pool with a short timeout (`READYZ_TIMEOUT_S`); 200
`{"status": "ready"}` or 503 `{"status": "not ready"}` (no error text: it is unauthenticated). Not counted by rate
limits, like `/healthz`. The image's `HEALTHCHECK` moves to it.

### kind and `make`
- `deploy/kind/cluster.yaml` — one control-plane node on the node image the pinned kind release defaults to
  (Kubernetes 1.37 for kind v0.33; kindnet enforces NetworkPolicy since kind v0.24). kubeconform validates against
  the same Kubernetes version.
- `Makefile` — `k8s-up` (cluster, `docker build`, `kind load`, `deploy/kind/secrets.sh` creates the Secret from
  generated values and optional provider keys in `.env` with `kubectl create secret --from-env-file` on a
  process-substituted file, so no value is on a command line, `helm upgrade --install --wait -f values-kind.yaml
  $(HELM_ARGS)`, then `k8s-smoke`), `k8s-smoke` (`deploy/kind/smoke.sh`), `k8s-down`, `helm-check` (lint +
  template + kubeconform + chart tests), `tf-check` (fmt, validate, test, tflint). CI passes
  `HELM_ARGS=--set embeddings.model=hash:256`, so the cluster downloads no model.
- `deploy/kind/smoke.sh` — port-forward the API; `/healthz`; `/health` with the key from `deploy/kind/.api-key`
  (git-ignored, mode 600; read from the file, never echoed); network policy: a throwaway pod without the API label
  fails to connect to mcp-offers within a timeout, `kubectl exec` into the API connects.

### Terraform `deploy/terraform/gcp`
Files: `versions.tf` (Terraform ≥ 1.9, `hashicorp/google` pinned), `variables.tf`, `network.tf` (VPC, subnet with
secondary ranges, Private Service Access for Cloud SQL, Cloud NAT for egress from private nodes, the Ingress's
global static address), `gke.tf` (Autopilot, private nodes, release channel REGULAR, Workload Identity is on by
default, the DNS-based control-plane endpoint so the pipeline reaches the API server through Google's front end
with IAM instead of an authorized-networks list; the provider's support for it is checked at implementation),
`sql.tf` (Postgres 16, private IP only, `ssl_mode = ENCRYPTED_ONLY`, backups + PITR, deletion protection; databases
`copilot` and `copilot_evals`; no users: the operator sets the password and writes `DATABASE_URL` into Secret
Manager, so no secret value enters the Terraform state; the `vector` extension is created by the app's
migrations), `secrets.tf` (one Secret Manager secret per entry of `secret_keys`, no versions), `registry.tf`
(Docker repository, cleanup policy), `storage.tf` (bucket: uniform access, public access prevention enforced,
versioning), `iam.tf` (workload GSA: `secretAccessor` per secret, `storage.objectUser` on the bucket, Workload
Identity binding for the chart's KSA; no Cloud SQL role, the app connects by private IP with a password),
`github.tf` (a Workload Identity pool and an OIDC provider for `token.actions.githubusercontent.com` with
`attribute_condition` on `assertion.repository`, `assertion.ref == "refs/heads/main"` and `assertion.environment
== "staging"`; a deployer service account the provider's principal may impersonate, with
`artifactregistry.writer` on the repository and `container.developer` on the project), `outputs.tf` (`github_variables`:
the pipeline's repository variables — project, provider name, deployer email, cluster and location, image
repository; the static address; and `helm_values`: a YAML document with the image repository, the workload service
account, the bucket, the Ingress address and name, the project and the forwarded ranges, for `helm -f`),
`.tflint.hcl` (google ruleset), `.terraform.lock.hcl` (committed, hashes for linux and darwin on amd64 and arm64),
`tests/plan.tftest.hcl` (`mock_provider "google"` with `mock_resource` defaults; runs use `command = apply`,
which against mock providers creates nothing, so computed values can be asserted; the assertions of AC10). Checkov skips, each
with a reason, as `#checkov:skip=` comments next to the resource.

### Pipeline `.github/workflows/deploy.yml`
Triggers: every pull request and push to `main`. Jobs:
- `chart` (setup-helm with Helm 4 pinned, kubeconform, `make helm-check` with `REQUIRE_HELM=1`), `terraform`
  (setup-terraform, setup-tflint, `make tf-check`), `scan` (checkov on `deploy/` with the chart's skip file
  `deploy/.checkov.yaml`, `trivy config deploy/` with `deploy/.trivyignore`; every skip carries a reason, checked
  by a test). These always run, so the deploy job's dependencies are never skipped.
- `changes` + `kind`: a paths check on the pull request's merge commit against its first parent (`deploy/`,
  `Dockerfile`, `.dockerignore`, `app/`, `agentkit/`, `kg/`, `retrieval/`, `mcp_servers/`, `config/`, `db/`,
  `scripts/`, `Makefile`, `pyproject.toml`, `uv.lock`, the workflow) gates the kind job on pull requests
  (kind-action installs kind only; `make k8s-up` with `HELM_ARGS` as above).
- `staging`: push to `main` only, `needs: [chart, terraform, scan]`, `environment: staging`, `concurrency: {group:
  deploy-staging, cancel-in-progress: false}`, `if: vars.GCP_WORKLOAD_IDENTITY_PROVIDER != ''`;
  `permissions: {contents: read, id-token: write}`; google-github-actions/auth with Workload Identity Federation
  as the deployer service account, build (`--build-arg PRELOAD_EMBEDDINGS=1`; `values-gke.yaml` sets
  `embeddings.preloaded`) and push to Artifact Registry unless the commit's tag already exists (tags are
  immutable, so a re-run reuses the image), get GKE credentials through the DNS endpoint, `helm upgrade --install
  --rollback-on-failure --wait --timeout 20m -f values-gke.yaml -f <HELM_VALUES_GKE> --set image.tag=$GITHUB_SHA`.
  The GCP settings are repository variables (a job's `if` cannot read environment variables), copied from the
  Terraform outputs `github_variables` and `helm_values`.
- `staging-not-configured`: push to `main` when the variable is empty; one step that prints a `::warning::`.

Third-party actions pinned to commit SHAs (GitHub's own `actions/*` by major tag, as in the other workflows);
trivy from its image pinned by digest, kubeconform by checksum; `persist-credentials: false`; no other job has
`id-token: write`.

## Interfaces
- HTTP: `GET /readyz` → 200 `{"status": "ready"}` | 503 `{"status": "not ready"}`; public, no rate limit.
- MCP: the HTTP transport is stateless; stdio is unchanged.
- Python: `scripts/k8s_index.py` (env `API_URL`, `ADMIN_TOKEN`, `INDEX_EXTRACTOR`, `INDEX_TIMEOUT_S`) → exit 0 on
  `done`, 1 on `error` or timeout; `scripts/sync_chart_config.py [--check]`.
- MCP client: `app/mcp_client.py::connections_from_settings` gives HTTP connections `per_request_http_client`
  (the SDK's timeouts, no idle connections).
- Make: `k8s-up`, `k8s-smoke`, `k8s-down`, `helm-check`, `tf-check`.
- Secret keys (one Secret): `DATABASE_URL`, `MCP_AUTH_TOKEN`, `API_KEYS`, `ADMIN_TOKEN` (the API's admin endpoints;
  the index job), optional `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` / `GOOGLE_API_KEY`, `POSTGRES_PASSWORD` (kind),
  `EVAL_DATABASE_URL` (evals).

## Data
No migration. New values keys documented in `values.yaml` comments. New setting: `READYZ_TIMEOUT_S` (default 2 s,
the `/readyz` query's limit). Everything else the chart sets is an existing setting passed through env.
Migrations stay forward-only and additive (a column or table is added in one release and dropped in a later one),
so the previous image runs against the new schema; that is what makes `--rollback-on-failure` safe after the init
container has migrated.

## Alternatives considered
| Option | Why not |
|---|---|
| MCP servers as sidecars of the API pod | Simpler file sharing, but they scale with the API (which must stay at one replica) and the network policy between them disappears; the spec asks for separate Deployments. |
| HPA on the API | Finding F1: two API processes on one database can resume each other's runs and split live events. One replica with `Recreate` until F1 is fixed. |
| Migrations as a `pre-install` hook Job | On a first install a pre-install hook runs before the chart's own resources exist: the kind Postgres StatefulSet and the Secret an ExternalSecret creates are not there yet, so the job fails. An init container on the singleton API runs after both and blocks the API until the schema is current. |
| `sessionAffinity: ClientIP` on the MCP Services | Affinity is per client address and the API is one address, so every call would go to one replica and the HPA would scale nothing. |
| Ingest job mounting the profile volume | An RWO volume cannot attach to a second node; the API already owns the profile folder and re-indexes it, so the job asks the API instead. |
| Filestore (RWX NFS) on GKE for the files | Minimum 1 TiB, about $160 a month for a few megabytes; GCS FUSE costs cents and needs only Workload Identity. |
| AWS (EKS, RDS) as the main target | Either works; GCP Autopilot removes node management and Cloud SQL supports pgvector. AWS stays a stretch. |
| `terraform plan` against a real project in CI | Needs credentials in every PR; mock-provider tests check the plan's shape without them, and staging applies nothing (the module is applied by an operator). |
| Secrets as chart values | They would sit in Helm release history (a Secret in the cluster) and in CI logs; the chart only references them. |
| Cloud SQL Auth Proxy sidecar with IAM database authentication | Stronger identity, but a sidecar per pod and token-based connections in every database client; private IP, a password from Secret Manager and SSL-only connections are enough here, and the proxy is a documented hardening step. |
| Installing the External Secrets Operator from this chart | A cluster-wide operator with its own CRDs and upgrade cycle; one cluster may run several releases. It is a prerequisite, like the Ingress controller. |
| Embedding model always baked into the image | Faster, offline starts, but a larger image for every deployment; it is a build argument (`PRELOAD_EMBEDDINGS`) and a values switch instead. |

## Risks and mitigations
- kind's network-policy support changes between versions → kind version pinned; the smoke test fails when a policy
  is not enforced (it expects the denied connection to time out).
- `readOnlyRootFilesystem` breaks a library that writes next to its code → caught by the kind smoke (every pod must
  become ready); writable paths are explicit emptyDirs.
- First start downloads the embedding model (time, egress) → startup probe with a long window; `/models` emptyDir;
  the `PRELOAD_EMBEDDINGS` build argument and `embeddings.preloaded` remove the download; CI's kind run uses the
  hash embedder.
- A failed upgrade rolls back the release but not the schema → migrations are forward-only and additive (Data);
  docs/deploy.md says so and how to restore from a point-in-time backup when that is not enough.
- The pipeline's identity could deploy from a fork or another branch → the federation provider's
  `attribute_condition` admits only this repository, `main` and the `staging` environment; the deployer service
  account can push images and deploy, nothing else.
- Open egress → documented residual with the fix (FQDN policies); the API is the only pod with provider keys.
- The chart and Terraform drift from the app → chart tests render and inspect the manifests; config files are
  synced with a check; `docs/deploy.md` references are resolved by a test.
- Unverified against a real GKE project → stated in docs/deploy.md and the CHANGELOG; plan-mode tests and policy scans
  cover what can be checked offline.

## ADRs
- `docs/adr/0018-kubernetes-on-gke-autopilot.md` — GKE Autopilot + Cloud SQL as the main target, AWS as stretch; the
  API as a singleton until F1; the stateless MCP transport; files on GCS FUSE on GKE; secrets only by reference
  through the External Secrets Operator; keyless deploys through Workload Identity Federation.
