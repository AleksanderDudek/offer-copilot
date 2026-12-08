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
dropped. Writable paths are size-limited emptyDirs (`/tmp`, `/models`). Ingress is denied by default. One
NetworkPolicy per allowed path opens it again: anyone may reach the API on port 8000; the MCP servers and Valkey
admit the API only; Postgres admits the API, the MCP servers and the evals job.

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
3. It creates the namespace `copilot` and the Secret `offer-copilot` with `deploy/kind/secrets.sh`. The script
   generates the API key, the admin token, the MCP token and the Postgres password once. It keeps them in
   git-ignored files with mode 600: `deploy/kind/.api-key`, `.admin-token`, `.mcp-token` and `.postgres-password`.
   It copies provider keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`) from `./.env` when they are
   there; without them the app falls back to what `config/models.yaml` allows. No value is printed or put on a
   command line.
4. It runs `helm upgrade --install` with `deploy/helm/offer-copilot/values-kind.yaml` and waits. The index hook
   runs before the command returns.
5. It runs `deploy/kind/smoke.sh`, which checks:
   - `/healthz`
   - `/health` with the API key
   - that a pod without the API's labels cannot reach `mcp-offers` (the network policy is enforced)
   - that the API pod can

To skip the embedding-model download, as CI does, run
`make k8s-up HELM_ARGS="--set embeddings.model=hash:256"`.

To open the UI:

```bash
kubectl --context kind-offer-copilot -n copilot port-forward svc/offer-copilot-api 8000:8000
# http://127.0.0.1:8000 — the API key is in deploy/kind/.api-key (the UI asks for it once)
```

**Last verified run (2026-12-09, macOS, Docker Desktop):** `make k8s-up` passed.
- Health was `ok` and all 3 MCP servers were reachable.
- The index hook indexed 22 chunks and 59 entities.
- The stray pod was blocked; the API connected.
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
  - the GCS FUSE files mount (`persistence.mode: gcsfuse`)
  - the Workload Identity annotation
  - the GKE Ingress with a managed certificate
  - External Secrets
  - `embeddings.preloaded: true`

  Its project-specific values are documentation examples. The real ones come from `terraform output -raw
  helm_values`, passed as a second file after it.

The keys you are most likely to change:

| Key | Default | What it does |
|---|---|---|
| `api.replicaCount` | 1 | Must stay 1 (see "One API replica" below); the chart refuses anything else |
| `api.forwardedAllowIps` | "" | Peers trusted to set `X-Forwarded-For`; on GKE, Google's front ends and the static address |
| `api.resources` | 250m / 768Mi, limit 2Gi | CPU requests only, no CPU limits (throttling stalls streams and probes) |
| `embeddings.model` | "" | `EMBEDDINGS_MODEL`; `hash:256` downloads nothing |
| `embeddings.preloaded` | false | The image holds the model (`--build-arg PRELOAD_EMBEDDINGS=1`); pods run offline for it |
| `persistence.mode` | pvc | `pvc` (one claim) or `gcsfuse` (a bucket through the GKE CSI driver) |
| `mcp.autoscaling` | 2–4, 70 % CPU | Every MCP server; at least 2 replicas |
| `index.extractor` | rules | The post-upgrade re-index; `auto` or `llm` spend tokens |
| `ingress.gke.timeoutSec` | 3600 | The load balancer's backend timeout; the run event stream and GraphQL WebSockets need it long |
| `externalSecrets.keys` | five keys | Secret Manager secrets to sync; keep only the provider keys you fill |
| `evals.enabled` | false | The nightly evals CronJob (real model calls, capped by `evals.maxCostUsd`) |
| `config.overrides` | {} | Replace one of `config/*.yaml` for this release |
| `networkPolicy.enabled` | true | The default-deny ingress and its allow rules |

`deploy/helm/offer-copilot/files/config/` holds copies of `config/*.yaml`. `scripts/sync_chart_config.py` keeps
them in step, and `make helm-check` fails when they differ.

## Secrets

The chart never holds a secret value. Every pod reads the Secret named by `secrets.existingSecret`
(`offer-copilot`), key by key. Each container gets only the keys it needs.

| Key | Read by | Format |
|---|---|---|
| `DATABASE_URL` | API (and its migrate init container), MCP servers | `postgresql://copilot:<password>@<host>:5432/copilot` (on Cloud SQL add `?sslmode=require`) |
| `MCP_AUTH_TOKEN` | API, MCP servers | 32+ random characters |
| `API_KEYS` | API | `id:key,id2:key2`, keys of 16+ characters |
| `ADMIN_TOKEN` | API, index hook | 16+ random characters (admin endpoints, re-index) |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY` | API, evals job | optional, those you use (`secrets.providerKeys`) |
| `POSTGRES_PASSWORD` | in-cluster Postgres | kind only |
| `EVAL_DATABASE_URL` | evals job | like `DATABASE_URL`, database `copilot_evals` |

Where the Secret comes from:

- **On kind:** `deploy/kind/secrets.sh` creates it (see above).
- **On GKE:** the **External Secrets Operator** writes it. The chart's `SecretStore` and `ExternalSecret`
  (`externalSecrets.enabled`) read the Secret Manager secret `offer-copilot-<KEY>` for each key. They
  authenticate as the chart's service account through Workload Identity. Terraform creates those secrets
  **without values** and grants the workload service account `secretAccessor` on each one.

  The operator itself is a **prerequisite**: the chart does not install it (step 4 below). A secret without a
  version stops the whole sync, so every key in `externalSecrets.keys` needs a value.

## Staging on GKE Autopilot

`deploy/terraform/gcp` builds everything the chart's GKE values expect:

- **Network:** a VPC with flow logs, an explicit deny of all other ingress, Cloud NAT, and the Ingress's global
  static address.
- **Cluster:** an Autopilot cluster with private nodes. Its control plane is reached through its DNS endpoint,
  with IAM; there is no IP endpoint.
- **Database:** Cloud SQL Postgres 16 with:
  - a private IP only and TLS enforced
  - point-in-time recovery and deletion protection
  - databases `copilot` and `copilot_evals`
- **Storage:** Secret Manager secrets, an Artifact Registry repository with immutable tags, and a private bucket
  for the files.
- **Identities:**
  - the workload service account for the chart
  - GitHub Workload Identity Federation with a deployer service account that may push images and deploy,
    nothing else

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

4. **External Secrets Operator** (once per cluster). Run:

   ```bash
   helm repo add external-secrets https://charts.external-secrets.io
   helm install external-secrets external-secrets/external-secrets \
     --namespace external-secrets --create-namespace --wait   # add --version to pin the release you tested
   ```

   The chart's `SecretStore` uses the `external-secrets.io/v1` API. On GKE, the operator finds the cluster's name
   and location through the metadata server.

5. **Database user.** Create the user the app connects as. Type the password at the prompt; it never goes on the
   command line:

   ```bash
   gcloud sql users create copilot --instance "$(terraform output -json database | jq -r .instance)" \
     --prompt-for-password
   ```

   The app's migrations create the `vector` extension. Users created this way may do so on Cloud SQL.

6. **Secret values.** Add one version to each secret in `terraform output secret_ids`. Each value is read from a
   prompt, so it stays out of the shell history:

   ```bash
   add_secret() { read -rsp "$1: " value; echo; printf '%s' "$value" | gcloud secrets versions add "offer-copilot-$1" --data-file=-; }
   add_secret DATABASE_URL        # postgresql://copilot:<password>@<private_ip>:5432/copilot?sslmode=require
   add_secret MCP_AUTH_TOKEN      # python -c "import secrets; print(secrets.token_urlsafe(32))"
   add_secret API_KEYS            # e.g. me:<key>
   add_secret ADMIN_TOKEN
   add_secret ANTHROPIC_API_KEY   # and any other provider key you added to externalSecrets.keys
   add_secret EVAL_DATABASE_URL   # only with evals.enabled; database copilot_evals
   ```

   The private IP is in `terraform output -json database`. Remove the keys you do not fill from
   `externalSecrets.keys`, and from the Terraform variable `secret_keys`.

7. **GitHub.**
   1. Create the environment `staging` and limit its deployment branches to `main`. Add required reviewers if
      you want a manual gate.
   2. Set the **repository** variables. A job's `if` cannot read environment variables, and the workflow decides
      whether to deploy from `GCP_WORKLOAD_IDENTITY_PROVIDER`:

      ```bash
      terraform output -json github_variables | jq -r 'to_entries[] | "\(.key)=\(.value)"' > /tmp/gh-vars.env
      gh variable set -f /tmp/gh-vars.env && rm /tmp/gh-vars.env
      terraform output -raw helm_values | gh variable set HELM_VALUES_GKE
      ```

   These are identifiers, not secrets. No GitHub secret is needed: the workflow exchanges its OIDC token for the
   deployer's short-lived credentials.

8. **Deploy.** Push to `main`. The `staging` job runs after the chart, Terraform and scan jobs:
   1. It builds the image with the embedding model baked in.
   2. It pushes the image as `<IMAGE_REPOSITORY>:<commit SHA>`, unless that tag exists already.
   3. It runs
      `helm upgrade --install --rollback-on-failure --wait --timeout 20m -f values-gke.yaml -f <HELM_VALUES_GKE>`.

   Without the variables, a `staging-not-configured` job leaves a warning instead.

To deploy by hand with the same result, run the job's `helm upgrade` command with your own credentials. Use a
`--set image.tag=` value that exists in the registry.

### Rolling back

`--rollback-on-failure` returns to the previous release when the new one does not become ready. To go back on
purpose:

```bash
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

The network policies restrict ingress only. Egress stays open because:
- the API calls the model providers;
- `mcp-offers` fetches offer pages by URL;
- the pods without a preloaded model download it from Hugging Face.

On GKE the private nodes leave through Cloud NAT. To harden this, add FQDN egress policies. GKE offers them as
`FQDNNetworkPolicy` with Dataplane V2; check that your cluster's edition includes them. List the provider API hosts
for the API and the job boards for `mcp-offers`, and deny everything else. Provider keys reach only the API and the
evals job.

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

On GKE, the profile documents and offer uploads live in the Terraform bucket, mounted through the GKE GCS FUSE CSI
driver as uid 1000. The API mounts them read-write; `mcp-offers` mounts uploads read-only. GCS FUSE is not a POSIX
file system: there are no file locks and listings are slower. The app only writes whole files, which GCS FUSE
handles. The bucket keeps old versions for 30 days.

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
