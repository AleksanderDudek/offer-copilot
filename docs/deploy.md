# Deploying Offer Copilot on Kubernetes

This guide covers the Helm chart, a local cluster on kind, and staging on GKE Autopilot, which the Terraform module
builds and the deploy workflow updates. The decisions behind it are in ADR 0018
(`docs/adr/0018-kubernetes-deployment.md`); the feature spec is `specs/014-kubernetes-and-terraform/`.

For one machine, docker compose (README, "Quick start") is still the simplest way to run the app.

## What runs in the cluster

| Workload | Kind | Replicas | Notes |
|---|---|---|---|
| `offer-copilot-api` | Deployment | exactly 1 | FastAPI and the web UI. Runs migrations in an init container. `Recreate` rollouts |
| `offer-copilot-mcp-offers`, `-profile-kb`, `-tracker` | Deployment + HPA + PDB | 2–4 each | Stateless MCP over HTTP; only the API may connect |
| `offer-copilot-valkey` | Deployment | 1 | Rate-limit counters, nothing durable; only the API may connect |
| `offer-copilot-postgres` | StatefulSet | 1 | kind only (`postgresql.enabled`); on GKE the database is Cloud SQL |
| `offer-copilot-index` | Job (Helm hook) | — | After every install and upgrade, asks the API to re-index the profile |
| `offer-copilot-evals` | CronJob | — | Optional nightly golden smoke set (`evals.enabled`) |

Every pod runs as a non-root user with a read-only root filesystem, no privilege escalation and all capabilities
dropped. Writable paths are size-limited emptyDirs (`/tmp`, `/models`).

Ingress is denied by default. One NetworkPolicy per allowed path opens it again:
- anyone may reach the API on port 8000;
- the MCP servers and Valkey admit the API only;
- Postgres admits the API, the MCP servers and the evals job.

Egress is limited for every pod that needs no internet (`networkPolicy.egress.enabled`):
- Valkey and Postgres open no connection at all.
- The index job reaches DNS and the API.
- `mcp-profile-kb` and `mcp-tracker` reach DNS and the database. They also get HTTPS, but only for the first
  download of the embedding model when the image does not hold it.

The API, `mcp-offers` and the evals job keep open egress (see "Egress" below).

## Tools

The versions CI uses (the `Makefile` header and `.github/workflows/deploy.yml` name the same ones):

| Tool | Version | Used by |
|---|---|---|
| kind | v0.33.0 (node image Kubernetes 1.37.0, pinned by digest in the `Makefile`) | `make k8s-up` |
| Helm | v4.3.3 (Helm 4: `--rollback-on-failure` replaced `--atomic`) | everything chart-related |
| kubectl | any recent | `make k8s-up`, `make k8s-smoke` |
| kubeconform | v0.8.0 | `make helm-check` |
| Terraform | 1.17.3 | `make tf-check`, the GKE setup |
| tflint | 0.66.0 | `make tf-check` |
| checkov, trivy | 3.4.14, 0.77.0 | the policy scans |

## Local cluster on kind

```bash
make k8s-up      # cluster, image, Secret, chart, then the smoke test (about 2 minutes once the image is built)
make k8s-smoke   # the smoke test again, against the running install
make k8s-down    # delete the cluster
```

`make k8s-up` runs these steps, and is safe to run again:

1. It creates the cluster `offer-copilot` from `deploy/kind/cluster.yaml`, unless the cluster exists.
2. It builds the image and tags it with its content hash, so `helm upgrade` rolls the pods only when the image
   changed, then loads it into the node.
3. It creates the namespace `copilot` and the Secret `offer-copilot` with `deploy/kind/secrets.sh`.
   - The script generates the API key, the admin token, the MCP token and the two Postgres passwords once: the
     app's, and the evals user's.
   - It keeps them in git-ignored files with mode 600: `deploy/kind/.api-key`, `.admin-token`, `.mcp-token`,
     `.postgres-password` and `.evals-password`.
   - It copies provider keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`) from `./.env` when they are
     there (`export` lines and Windows line endings are fine). Without them the app falls back to what
     `config/models.yaml` allows.
   - No value is printed or put on a command line.
4. It runs `helm upgrade --install` with `deploy/helm/offer-copilot/values-kind.yaml` and waits. The index hook
   runs before the command returns.
5. It runs `deploy/kind/smoke.sh`, which checks:
   - `/healthz`
   - `/health` with the API key: status `ok`, the database, every MCP server, a non-empty knowledge base
   - that a pod without the API's labels cannot reach `mcp-offers`: its connection must time out, because the
     policy drops it (a refused connection or a DNS failure would prove nothing)
   - that the API pod can

To skip the embedding-model download, as CI does, run
`make k8s-up HELM_ARGS="--set embeddings.model=hash:256"`. CI then runs `make image-preload-check`: it builds the
image staging runs, with the model baked in, and embeds a query offline on a read-only root filesystem.

The kind Postgres creates its databases on first start only. After a change to its init script, start from a new
cluster with `make k8s-down && make k8s-up`.

To open the UI:

```bash
kubectl --context kind-offer-copilot -n copilot port-forward svc/offer-copilot-api 8000:8000
# http://127.0.0.1:8000 — the API key is in deploy/kind/.api-key (the UI asks for it once)
```

**Last verified run (2026-12-09, macOS, Docker Desktop, a new cluster):** `make k8s-down && make k8s-up` passed.
- Health was `ok` and all 3 MCP servers were reachable through their egress policies.
- The index hook indexed 22 chunks and 59 entities.
- The stray pod's connection timed out; the API connected.
- The evals user was refused `CONNECT` on `copilot` and has `vector` in `copilot_evals`.
- A second run, with nothing changed, finished in about 2 minutes.

## Checks you can run without a cloud account

```bash
make helm-check   # helm lint, render each values file, kubeconform (vendored CRD schemas), chart tests
make tf-check     # terraform fmt/validate/test (mock providers, no backend), tflint, contract tests
uvx checkov==3.4.14 -d deploy --config-file deploy/.checkov.yaml
trivy config --exit-code 1 --ignorefile deploy/.trivyignore deploy/
```

The workflow `.github/workflows/deploy.yml` runs these checks on every pull request and every push to `main`.

- **checkov:** the chart's skipped checks are listed in `deploy/.checkov.yaml`. The Terraform module's skips sit
  inline as `#checkov:skip=ID:reason` comments.
- **trivy:** its ignores are in `deploy/.trivyignore`.
- **Reasons:** every skip and ignore carries a reason, and a test fails on one without.
- **kind in CI:** on pull requests that change what the image or the cluster runs, the workflow also runs
  `make k8s-up` on kind.

## Values files

The chart reads `values.yaml` first, then each `-f` file in order; later files win.

- `deploy/helm/offer-copilot/values.yaml`: the defaults, with a comment on every key.
- `deploy/helm/offer-copilot/values-kind.yaml`: the locally built image (`pullPolicy: Never`), Postgres in the
  cluster, one PVC for the files, and small requests.
- `deploy/helm/offer-copilot/values-gke.yaml`: the shape of a GKE install:
  - Artifact Registry
  - the GCS FUSE files mounts, a bucket per folder (`persistence.mode: gcsfuse`)
  - the Workload Identity annotations: the API, the offers server and External Secrets
  - the GKE Ingress with a managed certificate
  - External Secrets
  - `embeddings.preloaded: true`

  Its project-specific values are documentation examples. The real ones come from `terraform output -raw
  helm_values`, passed as a second file after it.
- `deploy/helm/offer-copilot/values-azure.yaml`: the shape of an AKS install with the Azure adapters (models,
  uploads, document analysis and search on Azure, Key Vault through External Secrets, a managed identity per pod
  that calls Azure). There is no Terraform for Azure; docs/azure.md lists the resources and roles.

The keys you are most likely to change:

| Key | Default | What it does |
|---|---|---|
| `api.replicaCount` | 1 | Must stay 1 (see "One API replica" below); the chart refuses anything else |
| `api.forwardedAllowIps` | "" | Peers trusted to set `X-Forwarded-For`; on GKE, Google's front ends and the static address |
| `api.resources` | 250m / 768Mi, limit 2Gi | CPU requests only, no CPU limits (throttling stalls streams and probes) |
| `embeddings.model` | "" | `EMBEDDINGS_MODEL`; `hash:256` downloads nothing |
| `embeddings.preloaded` | false | The image holds the model (`--build-arg PRELOAD_EMBEDDINGS=1`); pods run offline for it |
| `persistence.mode` | pvc | `pvc` (one claim) or `gcsfuse` (`persistence.gcsfuse.buckets`: profile and uploads, through the GKE CSI driver) |
| `database.serverCaCert` | "" | The database server's CA (PEM); when set, every connection checks the server's certificate (`PGSSLMODE=verify-ca`) |
| `mcp.autoscaling` | 2–4, 70 % CPU | Every MCP server; at least 2 replicas |
| `index.extractor` | rules | The post-upgrade re-index; `auto` or `llm` spend tokens |
| `ingress.gke.timeoutSec` | 3600 | The load balancer's backend timeout; the run event stream and GraphQL WebSockets need it long |
| `ingress.gke.securityPolicy`, `sslPolicy`, `hsts` | "", "", true | Cloud Armor policy and TLS policy by name (Terraform sets both); HSTS from the load balancer |
| `externalSecrets.keys` | five keys | Secret Manager secrets to sync; keep only the provider keys you fill |
| `evals.enabled` | false | The nightly evals CronJob (real model calls, capped by `evals.maxCostUsd`) |
| `config.overrides` | {} | Replace one of `config/*.yaml` for this release |
| `networkPolicy.enabled` | true | The default-deny ingress and its allow rules |
| `networkPolicy.egress.enabled`, `databaseCidr` | true, "" | Egress limits for the pods that need no internet; the MCP servers' rule needs the database's range on GKE (Terraform sets it) |

`deploy/helm/offer-copilot/files/config/` holds copies of `config/*.yaml`. `scripts/sync_chart_config.py` keeps
them in step, and `make helm-check` fails when they differ.

## Secrets

The chart never holds a secret value. Every pod reads the Secret named by `secrets.existingSecret`
(`offer-copilot`), key by key. Each container gets only the keys it needs.

| Key | Read by | Format |
|---|---|---|
| `DATABASE_URL` | API (and its migrate init container), MCP servers | `postgresql://copilot:<password>@<host>:5432/copilot` (TLS: see `database.serverCaCert`) |
| `MCP_AUTH_TOKEN` | API, MCP servers | 32+ random characters |
| `API_KEYS` | API | `id:key,id2:key2`, keys of 16+ characters |
| `ADMIN_TOKEN` | API, index hook | 16+ random characters (admin endpoints, re-index) |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY` | API, evals job | optional, those you use (`secrets.providerKeys`) |
| `POSTGRES_PASSWORD`, `POSTGRES_EVALS_PASSWORD` | in-cluster Postgres | kind only: the app's user and the evals user |
| `EVAL_DATABASE_URL` | evals job | `postgresql://copilot_evals:<password>@<host>:5432/copilot_evals`: its own user, which cannot open `copilot` |

Where the Secret comes from:

- **On kind:** `deploy/kind/secrets.sh` creates it (see above).
- **On GKE:** the **External Secrets Operator** writes it. The chart's `SecretStore` and `ExternalSecret`
  (`externalSecrets.enabled`) read the Secret Manager secret `<prefix><KEY>` for each key (`offer-copilot-` by
  default).
  - They authenticate as the service account `offer-copilot-secrets` through Workload Identity. No pod of the
    release runs as it.
  - Terraform creates those secrets **without values**. It grants that account's Google identity
    `secretAccessor` on each one, and nothing else.

  The operator itself is a **prerequisite**: the chart does not install it (step 5 below). A secret without a
  version stops the whole sync, so every key in `externalSecrets.keys` needs a value.

### Identities

Each pod runs as one of four Kubernetes service accounts. None mounts a Kubernetes API token. On GKE, Workload
Identity maps three of them to Google service accounts with narrow grants:

| Kubernetes service account | Google service account | Runs | May |
|---|---|---|---|
| `offer-copilot` | `offer-copilot-api` | the API | read and write objects in both buckets |
| `offer-copilot-mcp-offers` | `offer-copilot-offers` | `mcp-offers` | read objects in the uploads bucket |
| `offer-copilot-secrets` | `offer-copilot-secrets` | nothing: the `SecretStore` authenticates as it | read the app's Secret Manager secrets |
| `offer-copilot-internal` | none | every other pod | nothing on Google Cloud |

The names follow the release name. Terraform's `helm_values` sets `fullnameOverride` to its `name` variable, so
the chart's names match the Workload Identity bindings.

On AKS (`deploy/helm/offer-copilot/values-azure.yaml`), the same accounts map to Azure managed identities, and
`mcp-profile-kb` gets an account of its own when search runs on Azure AI Search; docs/azure.md lists the roles.
The Kubernetes API token stays off, but the Workload Identity webhook projects a token into each pod labelled
`azure.workload.identity/use`: the API, and `mcp-offers` and `mcp-profile-kb` when their Azure service is on. That
token is only for the exchange with Microsoft Entra ID (audience `api://AzureADTokenExchange`); the Kubernetes API
does not accept it. Unlabelled pods get none.

## Staging on GKE Autopilot

`deploy/terraform/gcp` builds everything the chart's GKE values expect:

- **Network:** a VPC with flow logs, an explicit deny of all other ingress, Cloud NAT, and the Ingress's global
  static address.
- **Cluster:** an Autopilot cluster with private nodes. Its control plane is reached through its DNS endpoint,
  with IAM; there is no IP endpoint.
- **Database:** Cloud SQL Postgres 16 with:
  - a private IP only and TLS enforced, with a CA of the instance's own (`server_ca_mode`)
  - point-in-time recovery and deletion protection
  - databases `copilot` and `copilot_evals`
  - `pgaudit` logging role changes and DDL, and Postgres logs for connections and DDL
- **Storage:** Secret Manager secrets, an Artifact Registry repository with immutable tags, and two private
  buckets, one for profile documents and one for offer uploads. Data Access audit logs are on for Cloud Storage
  and Secret Manager.
- **Edge:**
  - a Cloud Armor policy that blocks `/admin` from the internet, applies the CVE canary rule, and bans an IP for
    10 minutes above `edge_requests_per_minute` (default 600)
  - a TLS policy (`MODERN`, TLS 1.2 or later)
  - HSTS from the load balancer
- **Identities:**
  - the three Google service accounts in "Identities" above, each bound to its one Kubernetes service account
  - GitHub Workload Identity Federation. Only `.github/workflows/deploy.yml` on `main`, run by a push to this
    repository, may impersonate the deployer service account.
  - the deployer, which may push images and connect to the cluster, and nothing else on the project. A custom
    role grants it `container.clusters.get` and `container.clusters.connect`. What it may do inside the cluster is
    a Role in the release's namespace (`terraform output -raw deployer_rbac`, step 4). The Role allows the kinds
    the chart renders on GKE, with no Secrets and no volume claims. An admission policy refuses any pod that runs as
    `offer-copilot-secrets`.

Terraform never sees a secret value or a database password.

### First deploy

1. **State bucket and apply.** Create a GCS bucket for the Terraform state, with versioning on. Then run:

   ```bash
   cd deploy/terraform/gcp
   terraform init -backend-config="bucket=<state-bucket>" -backend-config="prefix=offer-copilot"
   terraform apply \
     -var project_id=<project> -var host=copilot.<your-domain> \
     -var github_repository=<owner>/<repo> -var github_repository_id="$(gh api repos/<owner>/<repo> --jq .id)"
   ```

2. **DNS.** Point an A record for the host at `terraform output -raw ingress_address`. The managed certificate is
   issued once the record resolves, which can take up to an hour.

3. **Cluster access.** Run:

   ```bash
   gcloud container clusters get-credentials offer-copilot --location <region> --dns-endpoint
   kubectl create namespace copilot
   ```

4. **The deployer's Role.** As the cluster's administrator, run:

   ```bash
   terraform output -raw deployer_rbac | kubectl apply -f -
   ```

   It holds the Role, its RoleBinding, and a cluster-wide admission policy that refuses any pod in the namespace
   running as `offer-copilot-secrets`. The deployer cannot change that policy. Apply the output again when a new
   chart version renders a new kind; a test checks the Role against what the chart renders.

5. **External Secrets Operator** (once per cluster). Run:

   ```bash
   helm repo add external-secrets https://charts.external-secrets.io
   helm install external-secrets external-secrets/external-secrets \
     --namespace external-secrets --create-namespace --wait   # add --version to pin the release you tested
   ```

   The chart's `SecretStore` uses the `external-secrets.io/v1` API. On GKE, the operator finds the cluster's name
   and location through the metadata server.

6. **Database users.** Create the user the app connects as. Type the password at the prompt; it never goes on
   the command line:

   ```bash
   gcloud sql users create copilot --instance "$(terraform output -json database | jq -r .instance)" \
     --prompt-for-password
   ```

   The app's migrations create the `vector` extension. Users created this way may do so on Cloud SQL.

   Next, connect as `copilot` from inside the cluster; the database has a private IP only. psql asks for the
   password:

   ```bash
   kubectl run psql -n copilot --rm -it --restart=Never --image=docker.io/library/postgres:16-alpine -- \
     psql "host=<private_ip> user=copilot dbname=copilot sslmode=require"
   ```

   Then turn on `pgaudit` (the instance's flags log role changes and DDL once the extension exists). With
   `evals.enabled`, also give the evals job its own user, one that cannot open the app's database. `\password`
   prompts, so the password stays out of the history:

   ```sql
   CREATE EXTENSION IF NOT EXISTS pgaudit;
   -- only with evals.enabled:
   CREATE ROLE copilot_evals LOGIN;
   \password copilot_evals
   REVOKE CONNECT ON DATABASE copilot FROM PUBLIC;
   GRANT CONNECT, TEMPORARY ON DATABASE copilot_evals TO copilot_evals;
   \connect copilot_evals
   CREATE EXTENSION IF NOT EXISTS pgaudit;
   CREATE EXTENSION IF NOT EXISTS vector;
   GRANT ALL ON SCHEMA public TO copilot_evals;
   ```

   Do not create `copilot_evals` with `gcloud sql users create`. Users created that way join
   `cloudsqlsuperuser` and may open every database.

7. **Secret values.** Add one version to each secret in `terraform output secret_ids`. Each value is read from a
   prompt, so it stays out of the shell history:

   ```bash
   prefix=$(terraform output -raw secret_prefix)
   add_secret() { read -rsp "$1: " value; echo; printf '%s' "$value" | gcloud secrets versions add "$prefix$1" --data-file=-; }
   add_secret DATABASE_URL        # postgresql://copilot:<password>@<private_ip>:5432/copilot
   add_secret MCP_AUTH_TOKEN      # python -c "import secrets; print(secrets.token_urlsafe(32))"
   add_secret API_KEYS            # e.g. me:<key>
   add_secret ADMIN_TOKEN
   add_secret ANTHROPIC_API_KEY   # and any other provider key you added to externalSecrets.keys
   add_secret EVAL_DATABASE_URL   # only with evals.enabled: postgresql://copilot_evals:<password>@<private_ip>:5432/copilot_evals
   ```

   - The private IP is in `terraform output -json database`.
   - Leave `sslmode` out of the URLs: a value in the URL overrides the chart's `PGSSLMODE=verify-ca`. `helm_values`
     passes the instance's CA (`database.serverCaCert`), so every connection checks the server's certificate.
   - Remove the keys you do not fill from `externalSecrets.keys`, and from the Terraform variable `secret_keys`.

8. **GitHub.**
   1. Create the environment `staging` and limit its deployment branches to `main`. Add required reviewers if
      you want a manual gate.
   2. Set the **repository** variables. A job's `if` cannot read environment variables, and the workflow decides
      whether to deploy from `GCP_WORKLOAD_IDENTITY_PROVIDER`:

      ```bash
      terraform output -json github_variables | jq -r 'to_entries[] | "\(.key)=\(.value)"' > /tmp/gh-vars.env
      gh variable set -f /tmp/gh-vars.env && rm /tmp/gh-vars.env
      terraform output -raw helm_values | gh variable set HELM_VALUES_GKE
      ```

   These are identifiers, not secrets, and include the release name and namespace (`HELM_RELEASE`,
   `K8S_NAMESPACE`). No GitHub secret is needed: the workflow exchanges its OIDC token for the deployer's
   short-lived credentials.
   3. Protect `main`: require a pull request and passing `ci` and `deploy` checks before merging. Whatever reaches
      `main` is deployed with the deployer's identity.

9. **Deploy.** Push to `main`. The `staging` job runs after the chart, Terraform and scan jobs:
   1. It stops at once, naming them, when a repository variable is missing.
   2. It builds the image with the embedding model baked in. trivy then scans it and fails on a fixable
      critical vulnerability. Both run before the job authenticates, so no credential file exists in the
      workspace yet; `.dockerignore` excludes it anyway.
   3. It authenticates and pushes the image as `<IMAGE_REPOSITORY>:<commit SHA>`, unless that tag exists already.
   4. It runs
      `helm upgrade --install --rollback-on-failure --wait --timeout 20m -f values-gke.yaml -f <HELM_VALUES_GKE>`.
      `HELM_DRIVER=configmap` keeps Helm's release records in ConfigMaps, since the deployer's Role has no access
      to Secrets.

   Without the variables, a `staging-not-configured` job leaves a warning instead.

To deploy by hand with the same result, run the job's `helm upgrade` command with your own credentials, after
`export HELM_DRIVER=configmap`. Without it Helm looks for the release in Secrets, finds none and tries a fresh
install. Use a `--set image.tag=` value that exists in the registry.

### Rolling back

`--rollback-on-failure` returns to the previous release when the new one does not become ready. To go back on
purpose:

```bash
export HELM_DRIVER=configmap
helm history offer-copilot -n copilot
helm rollback offer-copilot <revision> -n copilot --wait
```

This rolls back the pods, not the database (see "Migrations" below).

## Constraints and known limits

### One API replica (finding F1)

The API assumes it is the only process on its database. It falls short of that in three ways:
- Live run events stay in the process that runs the graph.
- On start-up, it fails every `running` run.
- Its model-call slots are per process.

A second replica would break running runs. So the chart refuses any other `api.replicaCount`, puts no HPA on the
API, and rolls it out with `Recreate`, which means a short outage on each deploy.

One process carries about 960 runs an hour on real models. The fix is described in `docs/reports/load-test.md`:
events over Postgres `LISTEN/NOTIFY`, run ownership with a heartbeat, and slots per replica. Until it lands, scale
up rather than out: raise `api.resources`.

### Egress

Egress is limited for Valkey, Postgres, the index job, `mcp-profile-kb` and `mcp-tracker` (see "What runs in the
cluster"); `mcp-profile-kb` also gets HTTPS when `azure.search.enabled` is on. A NetworkPolicy cannot name hosts,
so that HTTPS rule allows port 443 to any address: a residual risk, closed by private endpoints in the rule or an
FQDN policy (docs/azure.md, "On AKS"). It stays open for three workloads:
- the API, which calls the model providers;
- `mcp-offers`, which fetches offer pages by URL;
- the evals job, which calls the model providers.

On GKE the private nodes leave through Cloud NAT. To harden this further, add FQDN egress policies. GKE offers
them as `FQDNNetworkPolicy` with Dataplane V2; check that your cluster's edition includes them. List the provider
API hosts for the API and the evals job and the job boards for `mcp-offers`, and deny everything else. Provider
keys reach only the API and the evals job.

### Residual risks

These are known and accepted for staging; each has a cheaper control in place:

| Risk | In place | Fix when it matters |
|---|---|---|
| Valkey has no password | Only the API may connect (NetworkPolicy); it holds rate-limit counters, nothing personal | `requirepass` from the Secret |
| MCP traffic in the cluster is plain HTTP with a bearer token | Only the API may connect to the MCP servers (NetworkPolicy) | mTLS through a service mesh, or GKE's in-transit encryption |
| No Binary Authorization | The app image comes from this project's registry: immutable tags, scanned before the push. Valkey is pinned by digest | An attestation step in the deploy job and a policy on the cluster |
| `uvx checkov` and first-party `actions/*` are pinned by version, not by hash | Third-party actions are pinned by commit; trivy runs from an image pinned by digest | Hash-pinned requirements for checkov, commit pins for `actions/*` |
| The index job prints the API's error text | It never prints the token; the API's errors carry no secret values | — |
| The deployer can create workloads, so it could mount the app's Secret in a pod of its own | Only `deploy.yml` on a protected `main` may use it; no pod may run as the secrets identity; it cannot read Secrets directly | A pull-based deploy (for example Argo CD), so CI holds no cluster rights |

### Migrations are forward-only

The API's init container runs `scripts/migrate.py` before the new process starts. A rollback of the release does
not undo it.

Migrations must therefore stay **additive**: add a column or table in one release, and drop the old one in a later
release, once nothing reads it. That way the previous image still runs against the new schema.

When a migration does damage anyway, restore from a point-in-time backup. Cloud SQL clones the instance to a new
one at a chosen time:

```bash
gcloud sql instances clone <instance> <instance>-restored --point-in-time "2026-12-09T10:00:00Z"
```

Then point `DATABASE_URL` at the clone's private IP by adding a new secret version. The Secret refreshes within
`externalSecrets.refreshInterval`; restart the API with `kubectl rollout restart deploy/offer-copilot-api -n copilot`
to pick it up at once.

### The evals CronJob

`evals.enabled` runs the golden smoke set nightly with real models, so it costs money. `evals.maxCostUsd` caps
each run (default 1 USD).

The job runs in its own database (`EVAL_DATABASE_URL`) and never sees the user's `DATABASE_URL`. It starts the
MCP servers inside its own pod over stdio, so it does not touch the deployed servers. It needs the provider keys
in the Secret and egress to the providers. It prints its summary to the pod log. Results stay in an emptyDir and
are gone when the pod ends, so keep the log if you need the numbers.

### Files on GCS FUSE

On GKE, the profile documents and offer uploads live in two Terraform buckets, mounted through the GKE GCS FUSE CSI
driver as uid 1000.
- The API mounts both read-write.
- `mcp-offers` mounts the uploads bucket read-only. Its Google identity may only read objects in that bucket.

GCS FUSE is not a POSIX file system: there are no file locks and listings are slower. The app only writes whole
files, which GCS FUSE handles. The buckets keep old versions for 30 days.

### Not verified against a real project here

The GKE path is checked offline:
- `terraform test` plans the module against mock providers;
- checkov and trivy scan it;
- the chart is rendered and validated with the GKE values.

It has not been applied to a real GCP project from this repository. Expect to adjust quotas, organisation
policies (for example on external IPs or service account creation) and the API enablement delay on the first
apply.

## Troubleshooting

| Symptom | Look at |
|---|---|
| The API pod stays in `Init` | `kubectl logs deploy/offer-copilot-api -c migrate -n copilot`: database URL, network policy, Cloud SQL TLS |
| The API never becomes ready | `/readyz` checks the database. The startup probe allows 10 minutes for a first model download |
| `helm upgrade` times out on the index hook | `kubectl logs job/offer-copilot-index -n copilot`. The job prints progress, never the token |
| The Secret is missing on GKE | `kubectl describe externalsecret offer-copilot -n copilot`. Usually a secret without a version, or ESO not installed |
| An MCP server refuses requests | `MCP_ALLOWED_HOSTS` names the Service's short and full names; call the Service, not a pod IP |
| The certificate stays `Provisioning` | DNS must resolve the host to `ingress_address`; `kubectl describe managedcertificate -n copilot` |
| `helm` finds no release, or tries a fresh install over the running one | `export HELM_DRIVER=configmap`: the deploy job keeps the release records in ConfigMaps |
| `/admin/...` answers 403 through the load balancer | Cloud Armor blocks it from the internet. Use `kubectl port-forward svc/offer-copilot-api 8000:8000 -n copilot` |
| The deploy job's `helm upgrade` is forbidden | The deployer's Role is missing or older than the chart: apply `terraform output -raw deployer_rbac` again |
| `mcp-profile-kb` or `mcp-tracker` cannot reach the database on GKE | `networkPolicy.egress.databaseCidr` must hold the private services range (Terraform's `helm_values` sets it) |
