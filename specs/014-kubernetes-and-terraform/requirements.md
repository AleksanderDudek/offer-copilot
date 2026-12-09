# 014 — Kubernetes and Terraform: requirements

**Status:** implemented  ·  **Spec section:** docs/spec.md §14.2, §14.3, stage 15  ·  **Owner:** Offer Copilot  ·
**Depends on:** spec 013 complete (stage 14)

## Problem
Offer Copilot runs only under `docker compose` on one machine. A team that wants to run it for its users, or a
client who asks "how would this run in our cloud?", has no Kubernetes manifests, no infrastructure code and no
pipeline that deploys it. The load test (`docs/reports/load-test.md`, finding F1) also showed a constraint any
deployment must respect: one API process per database. Infrastructure written without tests drifts from the app
(a renamed setting, a new config file, a port) and fails only when someone deploys.

## User stories
- As an operator, I want a Helm chart that deploys the API and the MCP servers hardened by default (non-root,
  read-only root filesystem, network policies, probes, resource limits), so that I can run it on any cluster.
- As a developer, I want `make k8s-up` to give me the whole system on a local kind cluster with one command, and
  `make k8s-down` to remove it, so that I can test the chart without a cloud account.
- As a client's platform engineer, I want a Terraform module for GCP (GKE Autopilot, Cloud SQL with pgvector,
  Secret Manager, Artifact Registry, a bucket for profile and upload files) that passes `validate`, lint and a
  policy scan, so that I can review it before applying it.
- As a maintainer, I want CI to lint, render, validate and smoke-test the chart, check the Terraform, and deploy to
  staging after a merge when the cloud credentials exist, so that infrastructure breaks in a PR, not in a deploy.

## Acceptance criteria
Chart checks run in `tests/unit/test_helm_chart.py` by rendering the chart with `helm template` (skipped when `helm`
is not installed, unless `REQUIRE_HELM=1`, which CI sets). Terraform checks run with `terraform test` against mock
providers: no cloud credentials anywhere.

- **AC1 (the chart renders and validates)** — Given `deploy/helm/offer-copilot` with its default values,
  `values-kind.yaml` and `values-gke.yaml`, when `helm lint --strict` and `helm template … | kubeconform -strict`
  run against the schemas of the Kubernetes version the pinned kind node image runs, with the schemas of the
  custom resources the chart renders (ExternalSecret, SecretStore, BackendConfig, ManagedCertificate) vendored in
  `deploy/helm/schemas/`, then both pass for each values file.
- **AC2 (hardened pods)** — Given any of the three renderings, when the test inspects every pod template (Deployments,
  StatefulSets, Jobs, CronJobs), then each runs as a non-root user with a `RuntimeDefault` seccomp profile and no
  service-account token, and each container has `readOnlyRootFilesystem`, no privilege escalation, all capabilities
  dropped, CPU and memory requests and a memory limit; every long-running container has liveness and readiness
  probes; no image uses the tag `latest` in `values-gke.yaml`.
- **AC3 (one API process per database, F1)** — Given the chart, when it renders, then the API Deployment has one
  replica and the `Recreate` strategy, and no HorizontalPodAutoscaler targets it; when `api.replicaCount` is 2, then
  rendering fails with a message that names finding F1.
- **AC4 (MCP servers as services)** — Given the chart, when it renders, then each MCP server (offers, profile-kb,
  tracker) has a Deployment, a Service, a HorizontalPodAutoscaler (at least 2 replicas) and a PodDisruptionBudget;
  the API reaches them over `streamable_http` at their Service URLs; both sides take `MCP_AUTH_TOKEN` from the
  Secret; and each server's `MCP_ALLOWED_HOSTS` names its Service. Because a Service spreads connections over the
  replicas, the HTTP transport keeps no session on the server: given a client session opened against one server
  instance, when it calls a tool on a second instance of the same server, then the call succeeds (a test runs two
  instances in process). The gateway's HTTP client keeps no idle connection, so each call opens its own and the
  Service spreads calls across replicas, a new one included (a test counts the connections); the HPA's minimum of
  2 is for availability first.
- **AC5 (network policies)** — Given the chart, when it renders, then a policy denies ingress to every chart pod by
  default; MCP pods admit traffic only from API pods (and the index job does not reach them); Valkey admits only the
  API; the in-cluster Postgres (kind) admits only the app's pods and jobs; the API admits traffic on its port. Egress
  (after review) is denied to Valkey and Postgres, limited to DNS and the API for the index job, and to DNS and the
  database for the MCP servers that fetch nothing (HTTPS only for a first model download when the image lacks it);
  the API, mcp-offers and the evals job keep open egress. On kind, the smoke test shows that a connection from a pod
  without the API's label to an MCP server times out (dropped by the policy) while the API's connects.
- **AC6 (secrets and configuration)** — Given the chart, when it renders with default values, then it contains no
  `Secret` with data (pods take secrets from `secrets.existingSecret`, or, when `externalSecrets.enabled`, from an
  `ExternalSecret` read through a `SecretStore` the chart renders, which authenticates to GCP Secret Manager through
  Workload Identity as a Kubernetes service account of its own that no pod runs as; the External Secrets Operator
  is a prerequisite); only the API's and mcp-offers' service accounts carry a Google identity, every other pod runs
  as an internal account without one, and no pod mounts a Kubernetes API token;
  the Secret Manager secret ids the Terraform module creates are exactly the keys the chart maps; each container
  gets only the secret keys it uses (MCP servers: `DATABASE_URL`, `MCP_AUTH_TOKEN`; never a provider key);
  `values*.yaml` hold no secret values; the ConfigMap carries
  the repository's `config/*.yaml` files unchanged (`scripts/sync_chart_config.py --check` fails on drift); and a
  change to the configuration changes the pod templates' checksum annotation, so the pods roll.
- **AC7 (migrations and jobs)** — Given the chart, when it renders, then the API pod runs the migrations in an init
  container (`scripts/migrate.py`, which takes an advisory lock) and every other app container (API, MCP servers)
  starts with `APPLY_MIGRATIONS=false`; a `post-install,post-upgrade` hook Job asks the API to re-index the profile
  (`POST /admin/rebuild-index?extractor=<index.extractor>`, default `rules`, so an upgrade calls no model unless the
  operator chooses to, with `ADMIN_TOKEN` from the Secret, never an API key) and waits until it is done or failed;
  and, when `evals.enabled`, a CronJob runs the golden smoke set nightly (`concurrencyPolicy: Forbid`, a spend cap,
  the case ids of `evals/baseline/golden-smoke.json`, MCP over stdio inside the pod, results in an emptyDir, and
  `DATABASE_URL` taken from the Secret's `EVAL_DATABASE_URL` key, a user of its own that cannot connect to the
  user's database, so the pod never holds the user's data; the cap is a number above 0 and at most 20 USD). The
  index job's client exits 0 on `done` and 1 on `error` or its deadline (an error with another pass pending is not
  final), retries a refused connection, starts the re-index again if the API restarted and reports `idle`, and
  never writes the token to its output.
- **AC8 (probes the kubelet can use)** — Given the API, when the kubelet calls `GET /readyz` without credentials,
  then it answers 200 when the database answers within `READYZ_TIMEOUT_S` and 503 otherwise, and the body says no
  more than that; concurrent probes share one database query, whose answer is reused for `READYZ_CACHE_S`; the
  image's `HEALTHCHECK` uses it; `/healthz`
  stays the liveness probe.
- **AC9 (local cluster)** — Given Docker, `kind`, `helm` and `kubectl`, when `make k8s-up` runs, then it creates a
  kind cluster from `deploy/kind/cluster.yaml`, builds and loads the image, creates the Secret with generated values
  (never printed, never on a command line; the API key and the admin token go to git-ignored files
  `deploy/kind/.api-key` and `deploy/kind/.admin-token`; a failing step stops the target), installs the chart with `values-kind.yaml`, waits for
  every rollout and the index job, and runs the smoke test (`/healthz` 200; `/health` with the API key: status `ok`,
  every MCP server ok, the knowledge base not empty; the network-policy check of AC5); `make k8s-down` deletes the
  cluster. CI runs the same target on the pull requests AC11 names, with the hash embedder (no model download).
- **AC10 (Terraform for GCP)** — Given `deploy/terraform/gcp`, when `terraform fmt -check`, `terraform validate`,
  `tflint` and `checkov` (skips listed with a reason in the module) run, then they pass; and `terraform test` with
  mock providers asserts: an Autopilot cluster with private nodes on a release channel, its control plane reachable
  through the DNS-based endpoint (so a GitHub-hosted runner can deploy without a public IP endpoint); Cloud SQL
  Postgres 16 with a private IP only, SSL required, deletion protection, backups with point-in-time recovery, and a
  second database for the evaluations; Secret Manager secrets created without values, one per key the chart maps;
  an Artifact Registry Docker repository; two buckets (profile, uploads) with uniform access and public access
  prevention; three Google service accounts bound through Workload Identity, each to the one Kubernetes service
  account the chart names, with only the roles it needs (the API: object user on both buckets; mcp-offers: object
  viewer on uploads; External Secrets: secret accessor on the app's secrets); and a GitHub Workload Identity
  Federation pool and provider whose `attribute_condition` admits only this repository's `main` branch in the
  `staging` environment, from `deploy.yml` started by a push, impersonating a deployer service account that may
  only push to the repository and connect to the cluster (`artifactregistry.writer` on the repository; a custom
  role with `container.clusters.get` and `connect`). Its rights in the cluster are a namespaced Role
  (`deployer_rbac` output) with no access to Secrets, covering every kind the chart renders. After review the
  module also adds Cloud Armor and a TLS policy for the Ingress, Data Access audit logs and `pgaudit`.
- **AC11 (pipeline)** — Given `.github/workflows/deploy.yml`, when its test runs (`tests/unit/test_workflows.py`),
  then on every pull request and every push to `main` the workflow lints, renders and tests the chart with
  `REQUIRE_HELM=1`, checks the Terraform (fmt, validate, test, tflint) and scans `deploy/` with checkov and
  `trivy config` (each skip carries a reason, checked by a test); on pull requests that touch what the image or
  the cluster runs (`deploy/`, the `Dockerfile`, the Python packages, `config/`, `db/`, `scripts/`, the dependencies,
  the `Makefile` or the workflow) it runs `make k8s-up` on kind; and on a push to
  `main`, after the chart, Terraform and scan jobs, a `staging` job (GitHub environment `staging`, one deploy at a
  time) checks its variables, builds the image and scans it with trivy before it authenticates, then pushes it to
  Artifact Registry and runs `helm upgrade --install --rollback-on-failure` (release records in ConfigMaps) on
  staging through keyless OIDC (Workload Identity Federation, no JSON key), only when the GCP variables exist; when
  they do not, a separate job says so with a warning. The kind job also builds the preloaded image and embeds a
  query offline. Actions are pinned and checkouts keep no credentials.
- **AC12 (documentation)** — Given `docs/deploy.md` (kind, GKE with the Terraform module, the values files, where
  secrets come from and the External Secrets prerequisite, the first deploy, the F1 constraint, egress, forward-only
  migrations) and ADR 0018 (GKE Autopilot as the main target and AWS as a stretch, the single API replica, the
  stateless MCP transport, GCS FUSE for the files on GKE, secrets only by reference), when
  `tests/unit/test_deploy_docs.py` runs, then every `make` target, values key and file the guide names exists.

## Out of scope
- An AWS module (EKS, RDS, Secrets Manager, ECR): the spec's stretch alternative.
- vLLM on a GPU node pool (stretch, cost).
- Applying the Terraform or deploying to a real GKE cluster from here: there are no GCP credentials; the module is
  checked by validate, lint, policy scan and plan-mode tests with mock providers, and the staging job runs only
  where the credentials exist. This is stated in `docs/deploy.md`.
- Scaling the API beyond one replica (finding F1 stays open; its fix is its own stage).
- Langfuse, Jaeger and Ollama in the cluster (the chart takes their URLs as values).
- The legacy ATS MCP server (`mcp_servers/legacy_ats`): a demo adapter for an on-premise system, run under compose.

## Constitution check
- [x] LLM calls only through `agentkit.llm` with a named task — no new model call.
- [x] Data and network access only through MCP tools — unchanged; the chart keeps MCP behind network policies.
- [x] Provenance (`chunk_id`) for every fact the feature produces — not applicable (no new facts).
- [x] Untrusted input isolated; no write tools for writer/reviewer — unchanged.
- [x] Testable without API keys (fake provider) — the chart tests, Terraform tests and the kind smoke need no keys.
- [x] Secrets only in environment / Secret objects; never in values, logs or rendered manifests (AC6, AC9).
- [x] Every tracker change and human decision audited — unchanged.
