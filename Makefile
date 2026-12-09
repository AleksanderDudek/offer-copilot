# Kubernetes and chart checks (specs/014, docs/deploy.md). Everything else runs through uv and pnpm (README).
#
#   make k8s-up       kind cluster + image + Secret + chart, then the smoke test
#   make k8s-smoke    the smoke test against a running kind install
#   make k8s-down     delete the kind cluster
#   make helm-check   lint, render and validate the chart (kubeconform), chart tests
#   make tf-check     format, validate, test (mock providers) and lint the Terraform module; creates nothing
#   make image-preload-check  the image with the embedding model baked in works offline on a read-only root
#
# Recipe lines that run several commands start with $(STRICT): macOS ships GNU Make 3.81, which ignores
# .SHELLFLAGS, so a failed step would otherwise not stop the line.
#
# Pinned tools (CI installs the same versions): kind v0.33.0, Helm 4 (v4.3.3), kubeconform v0.8.0,
# Terraform 1.17.3, tflint 0.66.0.

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
STRICT := set -euo pipefail;

CLUSTER ?= offer-copilot
NAMESPACE ?= copilot
RELEASE ?= offer-copilot
IMAGE_REPO ?= offer-copilot
CHART := deploy/helm/offer-copilot
# The node image kind v0.33.0 defaults to; kubeconform validates against the same Kubernetes version.
KIND_NODE_IMAGE ?= kindest/node:v1.37.0@sha256:a1ed56cfb0e7b93589bdf97c8cd566405a265939e3620fc4f5de89adff580ae5
K8S_VERSION ?= 1.37.0
HELM_TIMEOUT ?= 15m
# Extra chart settings, e.g. HELM_ARGS="--set embeddings.model=hash:256" (CI: no model download)
HELM_ARGS ?=
DOCKER_BUILD_ARGS ?=
CONTEXT := kind-$(CLUSTER)
SCHEMAS := deploy/helm/schemas/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json
# helm-check switches the evals job on for every overlay. values-azure.yaml leaves the job's key out of the vault sync
# (the job is off there) and the chart refuses the job without it, so the check syncs these keys for that overlay.
AZURE_EVALS_KEYS := ["DATABASE_URL","MCP_AUTH_TOKEN","API_KEYS","ADMIN_TOKEN","AZURE_AI_API_KEY"]
TF_DIR := deploy/terraform/gcp

.PHONY: k8s-up k8s-smoke k8s-down helm-check tf-check image-preload-check

k8s-up:
	@for tool in docker kind helm kubectl; do command -v $$tool > /dev/null || { echo "$$tool is required" >&2; exit 1; }; done
	kind get clusters | grep -qx '$(CLUSTER)' || \
	  kind create cluster --name '$(CLUSTER)' --config deploy/kind/cluster.yaml --image '$(KIND_NODE_IMAGE)' --wait 120s
	docker build $(DOCKER_BUILD_ARGS) -t '$(IMAGE_REPO):dev' .
	@# a tag per image content, so `helm upgrade` rolls the pods when the image changed
	$(STRICT) tag="dev-$$(docker image inspect -f '{{.Id}}' '$(IMAGE_REPO):dev' | cut -d: -f2 | cut -c1-12)"; \
	  docker tag '$(IMAGE_REPO):dev' "$(IMAGE_REPO):$$tag"; \
	  kind load docker-image "$(IMAGE_REPO):$$tag" --name '$(CLUSTER)'; \
	  kubectl --context '$(CONTEXT)' create namespace '$(NAMESPACE)' --dry-run=client -o yaml \
	    | kubectl --context '$(CONTEXT)' apply -f - > /dev/null; \
	  CONTEXT='$(CONTEXT)' NAMESPACE='$(NAMESPACE)' FULLNAME='$(RELEASE)' deploy/kind/secrets.sh; \
	  helm upgrade --install '$(RELEASE)' '$(CHART)' --kube-context '$(CONTEXT)' --namespace '$(NAMESPACE)' \
	    -f '$(CHART)/values-kind.yaml' --set image.tag="$$tag" --wait --timeout '$(HELM_TIMEOUT)' $(HELM_ARGS); \
	  $(MAKE) --no-print-directory k8s-smoke IMAGE="$(IMAGE_REPO):$$tag"

k8s-smoke:
	CONTEXT='$(CONTEXT)' NAMESPACE='$(NAMESPACE)' FULLNAME='$(RELEASE)' \
	  IMAGE="$${IMAGE:-$$(kubectl --context '$(CONTEXT)' -n '$(NAMESPACE)' get deploy '$(RELEASE)-api' -o jsonpath='{.spec.template.spec.containers[0].image}')}" \
	  deploy/kind/smoke.sh

k8s-down:
	kind delete cluster --name '$(CLUSTER)'

helm-check:
	@for tool in helm kubeconform uv; do command -v $$tool > /dev/null || { echo "$$tool is required" >&2; exit 1; }; done
	uv run python scripts/sync_chart_config.py --check
	$(STRICT) for values in "" values-kind.yaml values-gke.yaml values-azure.yaml; do \
	  args=(); if [ -n "$$values" ]; then args=(-f "$(CHART)/$$values"); fi; \
	  evals=(--set evals.enabled=true); \
	  if [ "$$values" = values-azure.yaml ]; then evals+=(--set-json 'externalSecrets.keys=$(AZURE_EVALS_KEYS)'); fi; \
	  echo "== $${values:-values.yaml}"; \
	  helm lint --strict '$(CHART)' $${args[@]+"$${args[@]}"}; \
	  helm template '$(RELEASE)' '$(CHART)' $${args[@]+"$${args[@]}"} "$${evals[@]}" \
	    | kubeconform -strict -summary -kubernetes-version '$(K8S_VERSION)' \
	        -schema-location default -schema-location '$(SCHEMAS)' -; \
	done
	REQUIRE_HELM=1 uv run pytest -q tests/unit/test_helm_chart.py tests/unit/test_sync_chart_config.py

tf-check:
	@for tool in terraform tflint uv; do command -v $$tool > /dev/null || { echo "$$tool is required" >&2; exit 1; }; done
	terraform -chdir='$(TF_DIR)' fmt -check -recursive
	@# no backend: nothing is read from or written to a real state; the lock file pins the provider
	terraform -chdir='$(TF_DIR)' init -backend=false -input=false -lockfile=readonly
	terraform -chdir='$(TF_DIR)' validate
	terraform -chdir='$(TF_DIR)' test
	tflint --chdir='$(TF_DIR)' --init
	tflint --chdir='$(TF_DIR)' --format=compact
	uv run pytest -q tests/unit/test_terraform_contract.py

# The image staging runs: built with PRELOAD_EMBEDDINGS=1, it must embed with no network, a read-only root and the
# chart's settings for a preloaded model (embeddings.preloaded).
image-preload-check:
	docker build $(DOCKER_BUILD_ARGS) --build-arg PRELOAD_EMBEDDINGS=1 -t '$(IMAGE_REPO):preload' .
	docker run --rm --network none --read-only --user 1000:1000 --tmpfs /tmp \
	  -e FASTEMBED_CACHE_DIR=/opt/models -e HF_HUB_OFFLINE=1 -e HF_HOME=/tmp/hf '$(IMAGE_REPO):preload' \
	  python -c 'import asyncio; from agentkit.llm.embeddings import get_embedder; v = asyncio.run(get_embedder().embed_query("ok")); assert len(v) > 0; print("ok: the preloaded model embeds offline, dimension", len(v))'
