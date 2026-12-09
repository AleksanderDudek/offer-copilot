---
status: accepted
date: 2026-12-09
---

# 0018 — Kubernetes deployment: GKE Autopilot, one API replica, stateless MCP, secrets by reference

## Context and problem statement
Spec §14.2 asks for a Helm chart, a kind setup for local work, and a Terraform module for GCP or AWS (one as the
main target, the other as a stretch). The stage-12 load test left an open finding F1: the API assumes it is the
only process on its database. The MCP servers spoke a stateful HTTP transport, so a request that reached another
replica lost its session. Profile files and uploads lived on a local volume. The question is how to run all of
this on a managed cluster without breaking those assumptions, and without long-lived credentials.

## Decision drivers
- the least to operate for one maintainer: no node pools, upgrades or patching
- F1 stays true until it is fixed: one API process per database
- MCP servers scale and survive the loss of a pod
- no secret value in git, in Helm values, in the Terraform state or in CI
- a deploy from CI without a stored key, and only from this repository's `main`
- everything checkable offline: chart tests, a kind install, Terraform tests with mock providers, policy scans

## Considered options
1. **GKE Autopilot + Cloud SQL + Secret Manager** (Terraform module `deploy/terraform/gcp`), AWS as the stretch
2. **EKS + RDS + Secrets Manager**, GCP as the stretch
3. **Cloud Run** for the API and MCP servers, no Kubernetes

The API replica count:
- (a) one replica, the chart refuses any other count
- (b) several replicas behind an HPA, as §14.2 sketches, after fixing F1 first (2–3 days: events over
  `LISTEN/NOTIFY`, run ownership with a heartbeat)

The MCP transport:
- (a) stateless streamable HTTP, a new connection per call
- (b) sticky sessions on the Service

The files: (a) GCS bucket through the GKE GCS FUSE CSI driver, (b) Filestore (NFS) volume, (c) moving file access
to the GCS API in code.

Secrets: (a) External Secrets Operator syncing from Secret Manager, (b) the Secret Manager CSI driver, (c) a
Kubernetes Secret created by the pipeline.

## Decision outcome
Chosen: **option 1** with **one API replica**, **stateless MCP**, **GCS FUSE** and **External Secrets**, deployed
by a GitHub workflow through **Workload Identity Federation**.

- **Autopilot** has no nodes to manage. It bills by pod requests and enforces NetworkPolicy (Dataplane V2). Workload
  Identity and a control plane reachable through its **DNS endpoint** with IAM let a GitHub-hosted runner deploy
  with no public IP endpoint and no allowlist. EKS needs node groups, the VPC CNI's policy add-on and IRSA or
  Pod Identity, which is more to run for the same result. It stays the documented stretch. Cloud Run would
  rule out the network policies, the hooks and the CronJob that §14.2 lists. It would also add per-request
  timeouts that cut the run event stream.
- **One API replica** (`api.replicaCount` must be 1; the chart fails otherwise and names F1). There is no HPA on
  the API. Two processes on one database would mark each other's runs failed on start-up and split live events.
  The deployment uses `Recreate`, so the old and new pods never overlap during a rollout. F1's fix is planned work
  (docs/reports/load-test.md). Until it lands, one process carries about 960 runs an hour on real models,
  which is enough for the target use.
- **Stateless MCP over HTTP** (`stateless_http=True`). The gateway keeps no idle connections, so a call can land
  on any replica. Each server runs at least two replicas with an HPA and a PodDisruptionBudget. Sticky sessions
  would tie a run to one pod and fail with it.
- **GCS FUSE** keeps the app's file code unchanged: the buckets are mounted at the same paths, as uid 1000. There
  is one bucket per folder (profile, uploads), so each identity can be granted only the bucket it reads. Filestore
  costs a fixed minimum each month; rewriting file access for the GCS API is more change than the stage needs.
- **Secrets by reference**. Terraform creates the Secret Manager secrets with no versions and the Cloud SQL
  instance with no users. The operator adds the values. ESO writes the Kubernetes Secret the chart reads.
  - It authenticates through Workload Identity as a service account of its own, which no pod runs as. That
    account's Google identity may read the app's secrets and nothing else.
  - The CSI driver would mount files, but the app reads environment variables.
  - A Secret made by the pipeline would put values in CI.
- **An identity per need**. Only the API's identity may write the buckets. The offers server may read the uploads
  bucket. Every other pod runs as an account with no Google identity and no Kubernetes API token.
- **Keyless deploys**. The OIDC provider admits only tokens for:
  - this repository's id, `refs/heads/main` and the `staging` environment;
  - `.github/workflows/deploy.yml` started by a push.

  No JSON key exists. On the project, the deployer service account may push images and connect to the cluster
  (a custom role with `container.clusters.get` and `connect`), and nothing else. In the cluster, a namespaced Role
  allows it the kinds the chart renders and no Secrets; Helm keeps its release records in ConfigMaps.

### Consequences
- Good: the same chart runs on kind and on GKE. `make k8s-up` installs it end to end with the network policies
  enforced, and CI runs it on pull requests that change what the cluster runs.
- Good: nothing secret is stored in git, values, state or CI. A workflow cannot deploy from a fork, another
  branch, or any file but `deploy.yml`. The deployer cannot read the app's Secrets, and the image is built and
  scanned before any credential exists in the job.
- Good: the MCP servers scale and roll without dropping in-flight runs.
- Bad / trade-off: the API is a single point of failure and has a throughput ceiling until F1 is fixed. A rollout
  briefly takes it down (`Recreate`).
- Bad / trade-off: egress stays open for the API, mcp-offers and the evals job. The API and the evals job call
  model providers; mcp-offers fetches offers by URL. The other pods' egress is limited to DNS and what they call.
  FQDN egress policies are the documented next step.
- Bad / trade-off: a new kind in the chart needs the deployer's Role applied again by the cluster's administrator.
  A test keeps the Role and the chart in step.
- Bad / trade-off: a failed upgrade rolls back pods, not the schema. Migrations must stay forward-only and
  additive (docs/deploy.md).
- Bad / trade-off: the GKE path is checked offline (plan-mode tests with mock providers, policy scans), not by an
  apply against a real project in this repository.

## Links
- docs/spec.md §14.2, §16 (stage 15) · Feature spec: specs/014-kubernetes-and-terraform
- Code: `deploy/helm/offer-copilot/`, `deploy/kind/`, `deploy/terraform/gcp/`, `.github/workflows/deploy.yml`,
  `mcp_servers/common.py` (stateless transport), `app/mcp_client.py` (connection per call)
- Guide: docs/deploy.md · Finding F1: docs/reports/load-test.md · ADR 0009 (the UI is served by the API, so there
  is no web Deployment)
