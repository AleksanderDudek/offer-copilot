# 014 — Kubernetes and Terraform: tasks

Starts after spec 013 is complete (stage 14 green and committed). One task at a time: test first, then code, then
tick the box and commit. Tools (`helm` 4, `kind`, `kubeconform`, `terraform`, `tflint`, `checkov`, `trivy`) are
pinned in the Makefile and the workflow.

- [x] **T1** — `GET /readyz` (`READYZ_TIMEOUT_S`), the Docker `HEALTHCHECK` on it · AC8 · `app/api/routes/system.py`,
  `app/config.py`, `Dockerfile` · test: `tests/unit/test_readyz.py` (200 with a working pool, 503 with a failing or
  slow one, no credentials needed, no error text in the body, not rate-limited, the image's healthcheck uses it)
- [x] **T1b** — stateless MCP HTTP transport; a connection per request from the gateway's HTTP client · AC4 ·
  `mcp_servers/common.py::http_app`, `app/mcp_client.py`, `docs/mcp-standards.md` · tests:
  `tests/unit/test_mcp_http_replicas.py` (a client session opened on one server instance calls a tool on a second
  instance; a stateful server would refuse it; the API's client opens a connection per request where a pooled one
  would reuse it), `tests/unit/test_mcp_auth.py` (HTTP connections carry the client factory, stdio ones do not)
- [ ] **T2** — chart skeleton: helpers (labels, pod and container security, writable paths), ServiceAccount, ConfigMap
  with synced config files, API Deployment + Service (singleton guard, `FORWARDED_ALLOW_IPS`), values files, the
  `PRELOAD_EMBEDDINGS` build argument · AC1, AC2, AC3, AC6 · `scripts/sync_chart_config.py`, `Dockerfile` · tests:
  `tests/unit/test_helm_chart.py` (render each values file; every pod hardened, every writable path a volume; API
  one replica, `Recreate`, no HPA, `replicaCount: 2` fails naming F1; no Secret with data; config files equal
  `config/*.yaml`; checksum changes with an override; `embeddings.preloaded` switches the cache directory),
  `tests/unit/test_sync_chart_config.py`
- [ ] **T3** — MCP servers, Valkey, Postgres (kind), network policies, Ingress + BackendConfig + ManagedCertificate,
  SecretStore + ExternalSecret, vendored CRD schemas · AC1, AC4, AC5, AC6 · tests: `tests/unit/test_helm_chart.py`
  (Deployment/Service/HPA/PDB per server; API env URLs and transport; allowed hosts; `APPLY_MIGRATIONS=false` on
  every app container; secrets per container: MCP pods get no provider keys; default-deny and each allow rule;
  `PGDATA` in a subdirectory; SecretStore and ExternalSecret only when enabled, keys equal `externalSecrets.keys`;
  the GKE values' backend timeout and forwarded ranges)
- [ ] **T4** — migrations init container, index hook (`scripts/k8s_index.py`), evals CronJob · AC7 · tests:
  `tests/unit/test_helm_chart.py` (the API's init container runs the migrations, the index hook's annotations,
  extractor and `ADMIN_TOKEN` source, evals off by default; when on: Forbid, spend cap, `DATABASE_URL` from
  `EVAL_DATABASE_URL`, stdio transport, results on an emptyDir, the ids of `golden-smoke.json`),
  `tests/unit/test_k8s_index.py` (done → 0, error → 1, timeout → 1, a refused connection is retried, `idle` after
  a start starts again, the extractor is sent, the token is sent and never logged)
- [ ] **T5** — kind: `deploy/kind/{cluster.yaml,secrets.sh,smoke.sh}`, `Makefile` (`k8s-up`, `k8s-smoke`, `k8s-down`,
  `helm-check`), ignore files · AC5, AC9 · run `make k8s-up` locally (the network-policy check of AC5 included)
  and record the outcome in `docs/deploy.md`; test: `tests/unit/test_makefile.py` (targets exist and call the
  scripts; `.api-key`, `.admin-token`, `.terraform/` and `*.tfstate*` are ignored by git and Docker; `secrets.sh`
  puts no value on a command line)
- [ ] **T6** — Terraform GCP module (network, GKE with the DNS endpoint, Cloud SQL with the eval database, secrets,
  registry, bucket, workload IAM, GitHub federation and deployer) + `terraform test` with mock providers,
  `.tflint.hcl`, checkov skips with reasons, `make tf-check` · AC10 · tests: `deploy/terraform/gcp/tests/plan.tftest.hcl`,
  `tests/unit/test_terraform_contract.py` (`secret_keys` equals the chart's `externalSecrets.keys`; every
  `#checkov:skip` has a reason); run fmt, validate, test, tflint, checkov, trivy config locally
- [ ] **T7** — `.github/workflows/deploy.yml`, chart policy skip files (`deploy/.checkov.yaml`, `deploy/.trivyignore`) ·
  AC11 · tests: `tests/unit/test_workflows.py` (checks on every PR and push; kind gated by paths; staging only on
  push to main, after chart, terraform and scan, in the `staging` environment with a concurrency group, only with
  the GCP variables, a separate warning job otherwise; OIDC permissions only on the staging job;
  `--rollback-on-failure`; SHAs pinned; `persist-credentials: false`; `REQUIRE_HELM=1`),
  `tests/unit/test_deploy_scans.py` (every skip has a reason)
- [ ] **T8** — `docs/deploy.md`, ADR 0018 · AC12 · test: `tests/unit/test_deploy_docs.py` (every `make` target, values
  key and path the guide names exists)
- [ ] **T9** — reviewer + security-reviewer subagents; fix findings
- [ ] **T10** — CHANGELOG (stage 15), README (deployment), `docs/spec.md` row 15 (its criterion "terraform plan
  czysty" reworded to what is checked: validate, lint, policy scan and plan-mode tests with mock providers),
  DECISIONS, plan P12 ticked, this spec's status `implemented`

## Verification
```bash
uv run ruff check . && uv run ruff format --check .
uv run mypy agentkit app kg retrieval mcp_servers
REQUIRE_HELM=1 uv run pytest -q tests/unit/test_helm_chart.py
make helm-check tf-check
make k8s-up && make k8s-down
uv run pytest -q
```
