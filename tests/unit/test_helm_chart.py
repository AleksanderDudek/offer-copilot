"""specs/014: the Helm chart keeps its promises (AC1-AC7), checked on what `helm template` renders.

Needs `helm` (Helm 4); skipped without it unless REQUIRE_HELM=1, which CI's chart job sets. Schema validation
(kubeconform) runs in `make helm-check`, not here: it fetches schemas, and unit tests stay offline.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy" / "helm" / "offer-copilot"
VALUES = {
    "default": (),
    "kind": ("values-kind.yaml",),
    "gke": ("values-gke.yaml",),
    "evals": ("values-kind.yaml",),
    "azure": ("values-azure.yaml",),
}
# Renderings beyond the values files: "evals" is kind with the nightly evals CronJob switched on
EXTRA = {"evals": ("--set", "evals.enabled=true")}
SECRET_KEYS = {
    "DATABASE_URL",
    "MCP_AUTH_TOKEN",
    "API_KEYS",
    "ADMIN_TOKEN",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GOOGLE_API_KEY",
    "POSTGRES_PASSWORD",
    "POSTGRES_EVALS_PASSWORD",
    "EVAL_DATABASE_URL",
}
POD_KINDS = {"Deployment", "StatefulSet", "Job", "CronJob"}
LONG_RUNNING = {"Deployment", "StatefulSet"}


def helm() -> str:
    found = shutil.which("helm")
    if found is None:
        if os.environ.get("REQUIRE_HELM") == "1":
            pytest.fail("helm is required (REQUIRE_HELM=1) but not on PATH")
        pytest.skip("helm not installed (CI's chart job runs these with REQUIRE_HELM=1)")
    return found


def _helm(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([helm(), *args], capture_output=True, text=True, check=False, timeout=60)


def _values_args(name: str) -> list[str]:
    return [*(a for f in VALUES[name] for a in ("-f", str(CHART / f))), *EXTRA.get(name, ())]


@lru_cache(maxsize=32)
def _render(name: str, extra: tuple[str, ...]) -> tuple[dict[str, Any], ...]:
    out = _helm("template", "oc", str(CHART), "--namespace", "copilot", *_values_args(name), *extra)
    assert out.returncode == 0, out.stderr
    return tuple(d for d in yaml.safe_load_all(out.stdout) if d)


def render(name: str = "default", *extra: str) -> list[dict[str, Any]]:
    return list(_render(name, extra))


def render_error(*extra: str) -> str:
    out = _helm("template", "oc", str(CHART), *extra)
    assert out.returncode != 0, "rendering should have failed"
    return out.stderr


def one(docs: list[dict[str, Any]], kind: str, name_suffix: str) -> dict[str, Any]:
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"].endswith(name_suffix)]
    assert len(found) == 1, f"{kind} *{name_suffix}: {[d['metadata']['name'] for d in found]}"
    return found[0]


def pod_spec(doc: dict[str, Any]) -> dict[str, Any]:
    if doc["kind"] == "CronJob":
        spec: dict[str, Any] = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        return spec
    spec = doc["spec"]["template"]["spec"]
    return spec


def pods(docs: list[dict[str, Any]]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    for d in docs:
        if d["kind"] in POD_KINDS:
            yield d, pod_spec(d)


def containers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return [*spec.get("initContainers", []), *spec["containers"]]


def env_of(container: dict[str, Any]) -> dict[str, Any]:
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container.get("env", [])}


def api_container(docs: list[dict[str, Any]]) -> dict[str, Any]:
    spec = pod_spec(one(docs, "Deployment", "-api"))
    return next(c for c in spec["containers"] if c["name"] == "api")


# ---- AC1 -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", VALUES)
def test_the_chart_lints_strictly_with_each_values_file(name: str) -> None:
    out = _helm("lint", "--strict", str(CHART), *_values_args(name))
    assert out.returncode == 0, out.stdout + out.stderr
    assert render(name)


# ---- AC2 -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", VALUES)
def test_every_pod_is_hardened(name: str) -> None:
    seen = 0
    for doc, spec in pods(render(name)):
        seen += 1
        where = f"{doc['kind']}/{doc['metadata']['name']}"
        sec = spec["securityContext"]
        assert sec["runAsNonRoot"] is True and sec["runAsUser"] > 0, where
        assert sec["seccompProfile"] == {"type": "RuntimeDefault"}, where
        assert spec["automountServiceAccountToken"] is False, where
        mounts_tmp = {m["mountPath"] for c in spec["containers"] for m in c.get("volumeMounts", [])}
        assert "/tmp" in mounts_tmp, f"{where}: /tmp must be a volume on a read-only root filesystem"
        for c in containers(spec):
            cs = c["securityContext"]
            assert cs["readOnlyRootFilesystem"] is True, (where, c["name"])
            assert cs["allowPrivilegeEscalation"] is False, (where, c["name"])
            assert cs["capabilities"] == {"drop": ["ALL"]}, (where, c["name"])
            res = c["resources"]
            assert {"cpu", "memory"} <= set(res["requests"]) and "memory" in res["limits"], (where, c["name"])
        if doc["kind"] in LONG_RUNNING:
            for c in spec["containers"]:
                assert "livenessProbe" in c and "readinessProbe" in c, (where, c["name"])
    assert seen


def test_gke_images_are_pinned() -> None:
    for _, spec in pods(render("gke", "--set", "image.tag=0123abc")):
        for c in containers(spec):
            assert ":" in c["image"].rsplit("/", 1)[-1] and not c["image"].endswith(":latest"), c["image"]


# ---- AC3 -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", VALUES)
def test_the_api_is_a_singleton(name: str) -> None:
    docs = render(name)
    api = one(docs, "Deployment", "-api")
    assert api["spec"]["replicas"] == 1
    assert api["spec"]["strategy"] == {"type": "Recreate"}
    targets = {d["spec"]["scaleTargetRef"]["name"] for d in docs if d["kind"] == "HorizontalPodAutoscaler"}
    assert api["metadata"]["name"] not in targets


def test_a_second_api_replica_is_refused_naming_f1() -> None:
    err = render_error("--set", "api.replicaCount=2")
    assert "F1" in err and "api.replicaCount must be 1" in err


# ---- AC6 -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", VALUES)
def test_secrets_are_only_referenced(name: str) -> None:
    docs = render(name)
    assert not [d for d in docs if d["kind"] == "Secret" and (d.get("data") or d.get("stringData"))]
    for doc, spec in pods(docs):
        for c in containers(spec):
            for e in c.get("env", []):
                if e["name"] in SECRET_KEYS:
                    ref = e["valueFrom"]["secretKeyRef"]
                    # the one renaming: the evals pod's DATABASE_URL is the Secret's EVAL_DATABASE_URL
                    want = (
                        "EVAL_DATABASE_URL"
                        if c["name"] == "evals" and e["name"] == "DATABASE_URL"
                        else e["name"]
                    )
                    assert "value" not in e and ref["key"] == want, (doc["metadata"]["name"], e)
                    assert ref["name"] == "offer-copilot"


def test_the_values_files_hold_no_secrets() -> None:
    for path in [CHART / "values.yaml", *(CHART / f for files in VALUES.values() for f in files)]:
        values = yaml.safe_load(path.read_text())
        assert not set(values.get("env") or {}) & SECRET_KEYS, path.name
        text = path.read_text().lower()
        for marker in ("sk-ant-", "password:", "token:", "postgresql://"):
            assert marker not in text, f"{path.name}: {marker}"


def test_the_api_gets_its_secret_keys_and_optional_provider_keys() -> None:
    env = {e["name"]: e for e in api_container(render()).get("env", [])}
    for key in ("DATABASE_URL", "MCP_AUTH_TOKEN", "API_KEYS", "ADMIN_TOKEN"):
        assert "optional" not in env[key]["valueFrom"]["secretKeyRef"], key
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY"):
        assert env[key]["valueFrom"]["secretKeyRef"]["optional"] is True, key


def test_the_config_map_carries_the_config_files_unchanged() -> None:
    cm = one(render(), "ConfigMap", "-config")
    assert cm["data"] == {p.name: p.read_text() for p in sorted((ROOT / "config").glob("*.yaml"))}
    mounts = {m["mountPath"]: m for m in api_container(render())["volumeMounts"]}
    for name in cm["data"]:
        m = mounts[f"/app/config/{name}"]
        assert m["subPath"] == name and m["readOnly"] is True


def _checksum(docs: list[dict[str, Any]]) -> str:
    template = one(docs, "Deployment", "-api")["spec"]["template"]
    checksum: str = template["metadata"]["annotations"]["checksum/config"]
    return checksum


def test_a_config_override_replaces_one_file_and_rolls_the_pods(tmp_path: Path) -> None:
    override = tmp_path / "override.yaml"
    override.write_text(yaml.safe_dump({"config": {"overrides": {"slo.yaml": "objectives: []\n"}}}))
    docs = render("default", "-f", str(override))
    data = one(docs, "ConfigMap", "-config")["data"]
    assert data["slo.yaml"] == "objectives: []\n"
    assert data["models.yaml"] == (ROOT / "config" / "models.yaml").read_text()
    assert _checksum(docs) != _checksum(render())


def test_an_override_of_a_file_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    override = tmp_path / "override.yaml"
    override.write_text(yaml.safe_dump({"config": {"overrides": {"nope.yaml": "a: 1\n"}}}))
    assert "config.overrides.nope.yaml" in render_error("-f", str(override))


# ---- writable paths, files and the embedding model ----------------------------------------------------------


def test_the_model_cache_is_a_volume_unless_the_image_has_the_model() -> None:
    api = api_container(render())
    env = env_of(api)
    assert env["HF_HOME"] == "/models/hf" and "FASTEMBED_CACHE_DIR" not in env  # the image sets /models
    assert "/models" in {m["mountPath"] for m in api["volumeMounts"]}
    pre = env_of(api_container(render("default", "--set", "embeddings.preloaded=true")))
    assert pre["FASTEMBED_CACHE_DIR"] == "/opt/models" and pre["HF_HUB_OFFLINE"] == "1"
    # GKE runs the pipeline's image, built with PRELOAD_EMBEDDINGS=1 (tests/unit/test_workflows.py)
    assert env_of(api_container(render("gke")))["FASTEMBED_CACHE_DIR"] == "/opt/models"
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert "ARG PRELOAD_EMBEDDINGS=0" in dockerfile and "/opt/models" in dockerfile


def test_the_embeddings_model_can_be_set_for_ci() -> None:
    env = env_of(api_container(render("kind", "--set", "embeddings.model=hash:256")))
    assert env["EMBEDDINGS_MODEL"] == "hash:256"


def test_kind_keeps_the_files_on_one_claim() -> None:
    docs = render("kind")
    claim = one(docs, "PersistentVolumeClaim", "-data")
    assert claim["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"
    mounts = {m["mountPath"]: m for m in api_container(docs)["volumeMounts"]}
    assert mounts["/app/data/profile"]["subPath"] == "profile"
    assert mounts["/app/data/uploads"]["subPath"] == "uploads"


def test_gke_mounts_a_bucket_per_folder_through_gcs_fuse_as_the_app_user() -> None:
    """One bucket each, so the offers server's identity can be granted the uploads bucket alone."""
    docs = render("gke")
    buckets = yaml.safe_load((CHART / "values-gke.yaml").read_text())["persistence"]["gcsfuse"]["buckets"]
    assert not [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
    api = one(docs, "Deployment", "-api")
    assert api["spec"]["template"]["metadata"]["annotations"]["gke-gcsfuse/volumes"] == "true"
    volumes = {v["name"]: v for v in pod_spec(api)["volumes"]}
    for folder in ("profile", "uploads"):
        csi = volumes[f"data-{folder}"]["csi"]
        assert csi["driver"] == "gcsfuse.csi.storage.gke.io"
        assert csi["volumeAttributes"]["bucketName"] == buckets[folder]
        options = csi["volumeAttributes"]["mountOptions"].split(",")
        assert {"uid=1000", "gid=1000", "file-mode=0640", "dir-mode=0750"} <= set(options)
        assert not [o for o in options if o.startswith("only-dir")]
    offers = {v["name"]: v for v in pod_spec(one(docs, "Deployment", "-mcp-offers"))["volumes"]}
    assert offers["data-uploads"]["csi"]["volumeAttributes"]["bucketName"] == buckets["uploads"]
    assert "data-profile" not in offers
    assert "persistence.gcsfuse.buckets.uploads is required" in render_error(
        "-f", str(CHART / "values-gke.yaml"), "--set", "persistence.gcsfuse.buckets.uploads="
    )


def test_forwarded_headers_are_trusted_only_from_the_load_balancer() -> None:
    assert "FORWARDED_ALLOW_IPS" not in env_of(api_container(render()))
    allowed = env_of(api_container(render("gke")))["FORWARDED_ALLOW_IPS"].split(",")
    assert {"130.211.0.0/22", "35.191.0.0/16"} <= set(allowed)


def test_the_api_probes_use_the_public_endpoints() -> None:
    api = api_container(render())
    assert api["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert api["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert api["startupProbe"]["httpGet"]["path"] == "/healthz"


# ---- AC4: the MCP servers ----------------------------------------------------------------------------------

MCP = {"offers": 8101, "profile-kb": 8102, "tracker": 8103}
# Env names the chart sets that are not the app's settings: libraries, uvicorn and the Postgres image
NOT_APP_SETTINGS = {"HF_HOME", "HF_HUB_OFFLINE", "FASTEMBED_CACHE_DIR", "FORWARDED_ALLOW_IPS", "PGDATA"}
NOT_APP_SETTINGS |= {"POSTGRES_USER", "POSTGRES_DB", "POSTGRES_PASSWORD"}
NOT_APP_SETTINGS |= {
    "AZURE_TOKEN_CREDENTIALS"
}  # azure-identity's DefaultAzureCredential reads it (specs/015)
# ... and names read by the scripts the jobs run
READ_BY = {
    "API_URL": "scripts/k8s_index.py",
    "INDEX_EXTRACTOR": "scripts/k8s_index.py",
    "INDEX_TIMEOUT_S": "scripts/k8s_index.py",
    "EVAL_RESULTS_DIR": "evals/common.py",
    "AZURE_AI_ENDPOINT": "config/models.yaml",  # the azure provider's base_url_env
    "AZURE_AI_API_KEY": "config/models.yaml",  # the azure provider's api_key_env (the evals job's key)
}


def app_containers(docs: list[dict[str, Any]]) -> Iterator[tuple[str, dict[str, Any]]]:
    for doc, spec in pods(docs):
        component = doc["metadata"]["labels"]["app.kubernetes.io/component"]
        if component in {"valkey", "postgres"}:
            continue
        for c in containers(spec):
            yield f"{doc['metadata']['name']}/{c['name']}", c


@pytest.mark.parametrize("name", VALUES)
def test_each_mcp_server_is_a_scaled_service(name: str) -> None:
    docs = render(name)
    for server, port in MCP.items():
        dep = one(docs, "Deployment", f"-mcp-{server}")
        c = pod_spec(dep)["containers"][0]
        assert c["command"][:3] == ["python", "-m", f"mcp_servers.{server.replace('-', '_')}.server"]
        assert c["command"][3:] == ["--transport", "http", "--host", "0.0.0.0", "--port", str(port)]
        svc = one(docs, "Service", f"-mcp-{server}")
        assert svc["spec"]["ports"][0]["port"] == port
        hpa = one(docs, "HorizontalPodAutoscaler", f"-mcp-{server}")
        assert hpa["spec"]["scaleTargetRef"]["name"] == dep["metadata"]["name"]
        assert hpa["spec"]["minReplicas"] >= 2
        pdb = one(docs, "PodDisruptionBudget", f"-mcp-{server}")
        assert pdb["spec"]["minAvailable"] == 1
        assert pdb["spec"]["selector"]["matchLabels"] == dep["spec"]["selector"]["matchLabels"]
        hosts = env_of(c)["MCP_ALLOWED_HOSTS"].split(",")
        assert f"{svc['metadata']['name']}:*" in hosts
        assert f"{svc['metadata']['name']}.copilot.svc.cluster.local:*" in hosts


def test_the_api_reaches_the_mcp_servers_over_http_at_their_services() -> None:
    docs = render()
    env = env_of(api_container(docs))
    assert env["MCP_TRANSPORT"] == "streamable_http"
    for server, port in MCP.items():
        svc = one(docs, "Service", f"-mcp-{server}")["metadata"]["name"]
        assert env[f"MCP_{server.upper().replace('-', '_')}_URL"] == f"http://{svc}:{port}/mcp"
    assert env["REDIS_URL"] == f"redis://{one(docs, 'Service', '-valkey')['metadata']['name']}:6379/0"


@pytest.mark.parametrize("name", VALUES)
def test_every_env_name_is_a_setting_the_app_reads(name: str) -> None:
    """A misspelt name would be ignored silently; every plain name is a field of the app's settings."""
    from agentkit.settings import AgentkitSettings
    from app.config import Settings
    from retrieval.azure.settings import AzureSettings
    from retrieval.config import RetrievalEnv

    settings = (Settings, AgentkitSettings, AzureSettings, RetrievalEnv)
    fields = {f.upper() for model in settings for f in model.model_fields}
    for where, c in app_containers(render(name)):
        unknown = (
            {e["name"] for e in c.get("env", [])} - fields - NOT_APP_SETTINGS - SECRET_KEYS - set(READ_BY)
        )
        assert not unknown, (where, unknown)
    for env_name, reader in READ_BY.items():
        assert env_name in (ROOT / reader).read_text(), (env_name, reader)


@pytest.mark.parametrize("name", VALUES)
def test_only_the_migration_step_migrates(name: str) -> None:
    for where, c in app_containers(render(name)):
        env = env_of(c)
        if c["name"] != "migrate" and "DATABASE_URL" in env:
            assert env["APPLY_MIGRATIONS"] == "false", where


def _secret_keys(c: dict[str, Any]) -> set[str]:
    return {
        e["valueFrom"]["secretKeyRef"]["key"]
        for e in c.get("env", [])
        if "secretKeyRef" in e.get("valueFrom", {})
    }


@pytest.mark.parametrize("name", VALUES)
def test_each_container_gets_only_the_secrets_it_uses(name: str) -> None:
    docs = render(name)
    for server in MCP:
        c = pod_spec(one(docs, "Deployment", f"-mcp-{server}"))["containers"][0]
        assert _secret_keys(c) == {"DATABASE_URL", "MCP_AUTH_TOKEN"}, server
    for kind, suffix in (("Deployment", "-valkey"),):
        assert not _secret_keys(pod_spec(one(docs, kind, suffix))["containers"][0])
    if name == "kind":
        pg = pod_spec(one(docs, "StatefulSet", "-postgres"))["containers"][0]
        assert _secret_keys(pg) == {"POSTGRES_PASSWORD", "POSTGRES_EVALS_PASSWORD"}


def test_only_offers_reads_the_uploads_and_only_read_only() -> None:
    docs = render("kind")
    for server in MCP:
        mounts = {
            m["mountPath"]: m
            for m in pod_spec(one(docs, "Deployment", f"-mcp-{server}"))["containers"][0]["volumeMounts"]
        }
        assert "/app/data/profile" not in mounts, server
        if server == "offers":
            assert mounts["/app/data/uploads"]["readOnly"] is True
        else:
            assert "/app/data/uploads" not in mounts, server


# ---- Valkey and Postgres ----------------------------------------------------------------------------------


def test_valkey_keeps_nothing_on_disk() -> None:
    c = pod_spec(one(render(), "Deployment", "-valkey"))["containers"][0]
    args = c["args"]
    assert args[args.index("--save") + 1] == "" and args[args.index("--appendonly") + 1] == "no"


def test_postgres_runs_only_on_kind_with_its_data_in_a_subdirectory() -> None:
    assert not [d for d in render() if d["kind"] == "StatefulSet"]
    sts = one(render("kind"), "StatefulSet", "-postgres")
    c = pod_spec(sts)["containers"][0]
    mount = next(m["mountPath"] for m in c["volumeMounts"] if m["name"] == "data")
    pgdata = env_of(c)["PGDATA"]
    assert pgdata.startswith(mount + "/") and pgdata != mount
    assert {m["mountPath"] for m in c["volumeMounts"]} >= {"/var/run/postgresql", "/tmp"}


# ---- AC5: network policies ---------------------------------------------------------------------------------


def _policies(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {d["metadata"]["name"]: d for d in docs if d["kind"] == "NetworkPolicy"}


def _selects(selector: dict[str, Any], labels: dict[str, str]) -> bool:
    if any(labels.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
        return False
    for expr in selector.get("matchExpressions", []):
        if expr["operator"] != "In" or labels.get(expr["key"]) not in expr["values"]:
            return False
    return True


def _pod_labels(doc: dict[str, Any]) -> dict[str, str]:
    template = (
        doc["spec"]["jobTemplate"]["spec"]["template"]
        if doc["kind"] == "CronJob"
        else doc["spec"]["template"]
    )
    labels: dict[str, str] = template["metadata"]["labels"]
    return labels


def _admitted(docs: list[dict[str, Any]], target: dict[str, str], source: dict[str, str], port: int) -> bool:
    """Whether some policy selecting the target pod lets the source pod in on the port."""
    for pol in _policies(docs).values():
        if not _selects(pol["spec"]["podSelector"], target):
            continue
        for rule in pol["spec"].get("ingress", []):
            ports = {p["port"] for p in rule.get("ports", [])}
            if ports and port not in ports:
                continue
            peers = rule.get("from")
            if peers is None or any("podSelector" in p and _selects(p["podSelector"], source) for p in peers):
                return True
    return False


@pytest.mark.parametrize("name", VALUES)
def test_ingress_is_denied_by_default_and_allowed_only_on_the_paths_the_app_uses(name: str) -> None:
    docs = render(name)
    deny = next(p for p in _policies(docs).values() if p["metadata"]["name"].endswith("-default-deny"))
    assert deny["spec"]["policyTypes"] == ["Ingress"] and "ingress" not in deny["spec"]
    labels = {
        d["metadata"]["labels"]["app.kubernetes.io/component"]: _pod_labels(d)
        for d in docs
        if d["kind"] in POD_KINDS
    }
    for component, pod in labels.items():
        assert _selects(deny["spec"]["podSelector"], pod), component
    api, outsider = labels["api"], {"app": "debug"}
    job = labels["index"]  # a pod of the release that is not the API
    assert _admitted(docs, api, job, 8000)
    assert _admitted(docs, api, outsider, 8000)
    for server, port in MCP.items():
        target = labels[f"mcp-{server}"]
        assert _admitted(docs, target, api, port), server
        assert not _admitted(docs, target, outsider, port), server
        assert not _admitted(docs, target, job, port), server
    assert _admitted(docs, labels["valkey"], api, 6379)
    assert not _admitted(docs, labels["valkey"], labels["mcp-offers"], 6379)
    if "postgres" in labels:
        for component in ("api", *(f"mcp-{s}" for s in MCP)):
            assert _admitted(docs, labels["postgres"], labels[component], 5432), component
        assert not _admitted(docs, labels["postgres"], outsider, 5432)
        assert not _admitted(docs, labels["postgres"], labels["valkey"], 5432)
        assert not _admitted(docs, labels["postgres"], job, 5432)
        if "evals" in labels:
            assert _admitted(docs, labels["postgres"], labels["evals"], 5432)


# ---- AC6: External Secrets ----------------------------------------------------------------------------------


def test_external_secrets_are_rendered_only_when_enabled() -> None:
    assert not [d for d in render() if d["kind"] in {"ExternalSecret", "SecretStore"}]


def test_secret_manager_feeds_the_secret_through_workload_identity() -> None:
    docs = render("gke")
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    store = one(docs, "SecretStore", "-gcp")
    sa = one(docs, "ServiceAccount", "-secrets")
    assert store["spec"]["provider"]["gcpsm"]["auth"]["workloadIdentity"]["serviceAccountRef"] == {
        "name": sa["metadata"]["name"]
    }
    assert "iam.gke.io/gcp-service-account" in sa["metadata"]["annotations"]
    # only the operator's controller authenticates as it: no pod of the release can read Secret Manager
    assert all(spec["serviceAccountName"] != sa["metadata"]["name"] for _, spec in pods(docs))
    es = next(d for d in docs if d["kind"] == "ExternalSecret")
    assert es["spec"]["target"]["name"] == values["secrets"]["existingSecret"]
    assert es["spec"]["secretStoreRef"] == {"kind": "SecretStore", "name": store["metadata"]["name"]}
    data = {d["secretKey"]: d["remoteRef"]["key"] for d in es["spec"]["data"]}
    keys = values["externalSecrets"]["keys"]
    assert list(data) == keys
    assert all(remote == f"offer-copilot-{key}" for key, remote in data.items())
    assert set(keys) <= SECRET_KEYS and {"DATABASE_URL", "MCP_AUTH_TOKEN", "API_KEYS", "ADMIN_TOKEN"} <= set(
        keys
    )
    with_evals = next(
        d for d in render("gke", "--set", "evals.enabled=true") if d["kind"] == "ExternalSecret"
    )
    assert [d["secretKey"] for d in with_evals["spec"]["data"]] == [*keys, "EVAL_DATABASE_URL"]


# ---- GKE Ingress ---------------------------------------------------------------------------------------------


def test_the_gke_load_balancer_keeps_streams_open_and_checks_readiness() -> None:
    docs = render("gke")
    bc = one(docs, "BackendConfig", "-api")
    assert bc["spec"]["timeoutSec"] >= 3600
    assert bc["spec"]["healthCheck"]["requestPath"] == "/readyz"
    svc = one(docs, "Service", "-api")
    assert yaml.safe_load(svc["metadata"]["annotations"]["cloud.google.com/backend-config"]) == {
        "default": bc["metadata"]["name"]
    }
    ing = one(docs, "Ingress", "")
    assert ing["metadata"]["annotations"]["kubernetes.io/ingress.allow-http"] == "false"
    cert = one(docs, "ManagedCertificate", "")
    assert (
        ing["metadata"]["annotations"]["networking.gke.io/managed-certificates"] == cert["metadata"]["name"]
    )
    assert cert["spec"]["domains"] == [ing["spec"]["rules"][0]["host"]]
    assert (
        ing["spec"]["rules"][0]["http"]["paths"][0]["backend"]["service"]["name"] == svc["metadata"]["name"]
    )


def test_every_custom_resource_the_chart_renders_has_a_vendored_schema() -> None:
    """kubeconform (make helm-check) validates custom resources only against deploy/helm/schemas/."""
    core = {"", "apps", "batch", "policy", "autoscaling", "networking.k8s.io"}
    docs = [*render("gke", "--set", "evals.enabled=true"), *render("kind")]
    for doc in docs:
        group, _, version = doc["apiVersion"].rpartition("/")
        if group in core:
            continue
        schema = ROOT / "deploy" / "helm" / "schemas" / group / f"{doc['kind'].lower()}_{version}.json"
        assert schema.is_file(), f"{doc['kind']} ({doc['apiVersion']}): no {schema.relative_to(ROOT)}"


# ---- AC7: migrations, the index hook, the evals CronJob -------------------------------------------------------


def test_the_api_pod_migrates_before_it_starts() -> None:
    spec = pod_spec(one(render(), "Deployment", "-api"))
    (migrate,) = spec["initContainers"]
    assert migrate["name"] == "migrate" and migrate["command"] == ["python", "scripts/migrate.py"]
    assert _secret_keys(migrate) == {"DATABASE_URL"}
    assert "APPLY_MIGRATIONS" not in env_of(migrate)


def test_every_script_a_container_runs_exists() -> None:
    docs = [*render("evals"), *render("gke")]
    for _, spec in pods(docs):
        for c in containers(spec):
            words = " ".join(c.get("command", [])).replace("&&", " ").split()
            for i, word in enumerate(words[:-1]):
                if word == "python" and words[i + 1] != "-m":
                    assert (ROOT / words[i + 1]).is_file(), (c["name"], words[i + 1])


def test_the_index_hook_asks_the_api_after_install_and_upgrade() -> None:
    docs = render()
    job = one(docs, "Job", "-index")
    annotations = job["metadata"]["annotations"]
    assert annotations["helm.sh/hook"] == "post-install,post-upgrade"
    assert annotations["helm.sh/hook-delete-policy"] == "before-hook-creation"
    c = pod_spec(job)["containers"][0]
    assert c["command"] == ["python", "scripts/k8s_index.py"]
    env = env_of(c)
    assert env["API_URL"] == f"http://{one(docs, 'Service', '-api')['metadata']['name']}:8000"
    assert env["INDEX_EXTRACTOR"] == "rules"
    assert _secret_keys(c) == {"ADMIN_TOKEN"}  # never an API key, never the database
    assert job["spec"]["activeDeadlineSeconds"] > int(env["INDEX_TIMEOUT_S"])
    llm = env_of(
        pod_spec(one(render("default", "--set", "index.extractor=llm"), "Job", "-index"))["containers"][0]
    )
    assert llm["INDEX_EXTRACTOR"] == "llm"
    assert not [d for d in render("default", "--set", "index.enabled=false") if d["kind"] == "Job"]


def test_the_evals_cronjob_is_off_by_default() -> None:
    assert not [d for d in render("kind") if d["kind"] == "CronJob"]


def test_the_evals_cronjob_runs_the_smoke_cases_on_its_own_database() -> None:
    cron = one(render("evals"), "CronJob", "-evals")
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    assert cron["spec"]["jobTemplate"]["spec"]["backoffLimit"] == 0
    spec = pod_spec(cron)
    c = spec["containers"][0]
    script = c["command"][-1]
    smoke = yaml.safe_load((ROOT / "evals" / "baseline" / "golden-smoke.json").read_text())
    assert script.count("--only ") == len(smoke["where"]["meta.only"])
    for case in smoke["where"]["meta.only"]:
        assert f"--only {case}" in script
    assert "--max-cost 1" in script and "--profile cheap" in script
    env = env_of(c)
    assert env["MCP_TRANSPORT"] == "stdio"
    assert env["DATABASE_URL"]["secretKeyRef"]["key"] == "EVAL_DATABASE_URL"
    assert _secret_keys(c) == {"EVAL_DATABASE_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY"}
    results = next(m for m in c["volumeMounts"] if m["mountPath"] == env["EVAL_RESULTS_DIR"])
    volumes = {v["name"]: v for v in spec["volumes"]}
    assert "emptyDir" in volumes[results["name"]]


def test_kind_postgres_gives_the_evals_their_own_user_and_database() -> None:
    docs = render("kind")
    init = one(docs, "ConfigMap", "-postgres-init")
    script = init["data"]["10-evals-database.sh"]
    # the password comes from the environment (psql's \\getenv), never from the ConfigMap
    assert "\\getenv evals_password POSTGRES_EVALS_PASSWORD" in script
    assert "CREATE ROLE copilot_evals LOGIN PASSWORD :'evals_password';" in script
    assert "CREATE DATABASE copilot_evals OWNER copilot_evals;" in script
    assert "REVOKE CONNECT ON DATABASE copilot FROM PUBLIC;" in script, (
        "the evals user cannot open the user's data"
    )
    assert "CREATE EXTENSION IF NOT EXISTS vector;" in script.split("\\connect copilot_evals", 1)[1]
    c = pod_spec(one(docs, "StatefulSet", "-postgres"))["containers"][0]
    assert env_of(c)["POSTGRES_EVALS_PASSWORD"]["secretKeyRef"]["key"] == "POSTGRES_EVALS_PASSWORD"
    assert {m["mountPath"]: m["readOnly"] for m in c["volumeMounts"] if m["name"] == "init"} == {
        "/docker-entrypoint-initdb.d": True
    }


def test_evals_inputs_cannot_reach_the_shell() -> None:
    assert "not a golden case id" in render_error(
        "--set", "evals.enabled=true", "--set", "evals.only[0]=x;rm -rf /"
    )
    for cap in ("0", "21", "Inf", "1e9", "-1", "1;id"):
        assert "maxCostUsd" in render_error(
            "--set", "evals.enabled=true", "--set-string", f"evals.maxCostUsd={cap}"
        )
    for name in ("evalsUser", "evalsDatabase", "database", "user"):
        assert "must be a plain lower-case identifier" in render_error(
            "-f", str(CHART / "values-kind.yaml"), "--set", f"postgresql.{name}=x;drop"
        ), name


# ---- after review: identities, egress, the database's certificate, the edge, the deployer's Role -------------


def test_only_the_api_and_the_offers_server_have_a_google_identity() -> None:
    """Workload Identity per pod: the API (both buckets), mcp-offers (the uploads bucket, read-only); every other pod
    runs as the internal account, which has no Google identity and no Kubernetes API token."""
    docs = render("gke")
    accounts = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ServiceAccount"}
    annotated = {name for name, sa in accounts.items() if (sa["metadata"].get("annotations") or {})}
    assert annotated == {"oc-offer-copilot", "oc-offer-copilot-mcp-offers", "oc-offer-copilot-secrets"}
    assert all(sa["automountServiceAccountToken"] is False for sa in accounts.values())
    expected = {
        "api": "oc-offer-copilot",
        "mcp-offers": "oc-offer-copilot-mcp-offers",
        "mcp-profile-kb": "oc-offer-copilot-internal",
        "mcp-tracker": "oc-offer-copilot-internal",
        "valkey": "oc-offer-copilot-internal",
        "index": "oc-offer-copilot-internal",
        "evals": "oc-offer-copilot-internal",
    }
    for doc, spec in pods([*docs, *render("gke", "--set", "evals.enabled=true")]):
        component = doc["metadata"]["labels"]["app.kubernetes.io/component"]
        assert spec["serviceAccountName"] == expected[component], component
        assert spec["serviceAccountName"] in accounts, component
    for doc, spec in pods(render("kind")):
        if doc["metadata"]["labels"]["app.kubernetes.io/component"] == "postgres":
            assert spec["serviceAccountName"] == "oc-offer-copilot-internal"


def _egress(docs: list[dict[str, Any]], labels: dict[str, str]) -> list[dict[str, Any]] | None:
    """The egress rules that apply to a pod: None when no policy restricts its egress (all is allowed)."""
    rules: list[dict[str, Any]] | None = None
    for pol in _policies(docs).values():
        if "Egress" in pol["spec"].get("policyTypes", []) and _selects(pol["spec"]["podSelector"], labels):
            rules = [*(rules or []), *pol["spec"].get("egress", [])]
    return rules


def _ports(rules: list[dict[str, Any]]) -> set[int]:
    return {p["port"] for rule in rules for p in rule.get("ports", [])}


@pytest.mark.parametrize("name", ["kind", "gke"])
def test_egress_is_limited_for_every_pod_that_needs_no_internet(name: str) -> None:
    # gke: the address Terraform passes; kind: as CI installs it (no model download)
    extra = {
        "gke": ("--set", "networkPolicy.egress.databaseCidr=10.20.0.0/16"),
        "kind": ("--set", "embeddings.model=hash:256"),
    }[name]
    docs = render(name, *extra)
    labels = {
        d["metadata"]["labels"]["app.kubernetes.io/component"]: _pod_labels(d)
        for d in docs
        if d["kind"] in POD_KINDS
    }
    for component in ("valkey", "postgres"):
        if component in labels:
            assert _egress(docs, labels[component]) == [], component
    index = _egress(docs, labels["index"])
    assert index is not None and _ports(index) == {53, 8000}
    peers = [peer for rule in index for peer in rule.get("to", [])]
    assert peers and all(_selects(peer["podSelector"], labels["api"]) for peer in peers)
    for server in ("profile-kb", "tracker"):
        rules = _egress(docs, labels[f"mcp-{server}"])
        assert rules is not None, server
        db = next(r for r in rules if 5432 in _ports([r]))
        if name == "kind":
            assert _selects(db["to"][0]["podSelector"], labels["postgres"]), server
        else:
            assert db["to"] == [{"ipBlock": {"cidr": "10.20.0.0/16"}}], server
        # the image has the model (gke) or the model is hash: (CI): no HTTPS needed
        assert 443 not in _ports(rules), server
    # the API calls model providers and the offers server fetches offer pages: no egress policy
    assert _egress(docs, labels["api"]) is None
    assert _egress(docs, labels["mcp-offers"]) is None


def test_an_embeddings_server_may_download_its_model_only_when_the_image_lacks_it() -> None:
    docs = render("kind", "--set", "embeddings.model=BAAI/bge-small-en-v1.5")
    pod = _pod_labels(one(docs, "Deployment", "-mcp-profile-kb"))
    rules = _egress(docs, pod)
    assert rules is not None and 443 in _ports(rules)
    tracker = _egress(docs, _pod_labels(one(docs, "Deployment", "-mcp-tracker")))
    assert tracker is not None and 443 not in _ports(tracker), "the tracker embeds nothing"


def test_without_a_database_address_gke_renders_no_mcp_egress_policy_rather_than_a_broken_one() -> None:
    names = set(_policies(render("gke")))
    assert not [n for n in names if n.startswith("oc-offer-copilot-mcp-") and n.endswith("-egress")]


CA = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"


def test_database_connections_check_the_servers_certificate_when_its_ca_is_given() -> None:
    docs = render("gke", "--set", f"database.serverCaCert={CA}")
    (cm,) = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-db-ca")]
    assert cm["data"]["ca.pem"].strip() == CA
    checked = 0
    with_evals = render("gke", "--set", f"database.serverCaCert={CA}", "--set", "evals.enabled=true")
    for where, c in app_containers(with_evals):
        if not ({"DATABASE_URL", "EVAL_DATABASE_URL"} & _secret_keys(c)):
            continue
        env = env_of(c)
        assert env["PGSSLMODE"] == "verify-ca", where
        mount = next(m for m in c["volumeMounts"] if env["PGSSLROOTCERT"].startswith(m["mountPath"] + "/"))
        assert mount["readOnly"] is True, where
        checked += 1
    assert checked >= 6, "api, migrate, three MCP servers, evals"
    for where, c in app_containers(render("gke")):
        assert "PGSSLMODE" not in env_of(c), where


def test_the_gke_edge_has_its_tls_policy_armor_and_hsts() -> None:
    docs = render(
        "gke", "--set", "ingress.gke.sslPolicy=edge-tls", "--set", "ingress.gke.securityPolicy=edge-armor"
    )
    ing = one(docs, "Ingress", "")
    fc = one(docs, "FrontendConfig", "")
    assert (
        ing["metadata"]["annotations"]["networking.gke.io/v1beta1.FrontendConfig"] == fc["metadata"]["name"]
    )
    assert fc["spec"]["sslPolicy"] == "edge-tls"
    bc = one(docs, "BackendConfig", "-api")
    assert bc["spec"]["securityPolicy"] == {"name": "edge-armor"}
    assert "Strict-Transport-Security: max-age=31536000" in bc["spec"]["customResponseHeaders"]["headers"]
    plain = render("gke", "--set", "ingress.gke.sslPolicy=", "--set", "ingress.gke.securityPolicy=")
    assert not [d for d in plain if d["kind"] == "FrontendConfig"]
    assert "securityPolicy" not in one(plain, "BackendConfig", "-api")["spec"]


RBAC = ROOT / "deploy" / "terraform" / "gcp" / "templates" / "deployer-rbac.yaml.tftpl"


def test_the_deployers_role_covers_every_kind_the_chart_renders_and_no_secrets() -> None:
    role = next(d for d in yaml.safe_load_all(RBAC.read_text()) if d and d["kind"] == "Role")
    writable = {
        (group, resource)
        for rule in role["rules"]
        if {"create", "update", "patch", "delete"} <= set(rule["verbs"])
        for group in rule["apiGroups"]
        for resource in rule["resources"]
    }
    plural = {"NetworkPolicy": "networkpolicies", "Ingress": "ingresses"}
    every = render(
        "gke",
        *(
            "--set",
            "evals.enabled=true",
            "--set",
            f"database.serverCaCert={CA}",
            "--set",
            "ingress.gke.sslPolicy=p",
        ),
        *("--set", "networkPolicy.egress.databaseCidr=10.0.0.0/16"),
    )
    for doc in every:
        group = doc["apiVersion"].rpartition("/")[0]
        resource = plural.get(doc["kind"], doc["kind"].lower() + "s")
        assert (group, resource) in writable, f"{doc['kind']} ({doc['apiVersion']})"
    resources = {r for rule in role["rules"] for r in rule["resources"]}
    assert "secrets" not in resources and "pods/exec" not in resources and "*" not in resources


# ---- the AKS overlay (specs/015 AC18) -----------------------------------------------------------------------------

AZURE_KEYS = {
    "AZURE_AI_API_KEY",
    "AZURE_SEARCH_API_KEY",
    "AZURE_DOCUMENT_INTELLIGENCE_KEY",
    "AZURE_STORAGE_CONNECTION_STRING",
}
# the overlay with the evals job on: its key must also be synced from the vault
EVAL_KEYS = ["DATABASE_URL", "MCP_AUTH_TOKEN", "API_KEYS", "ADMIN_TOKEN", "AZURE_AI_API_KEY"]
AZURE_EVALS = ("--set", "evals.enabled=true", "--set-json", f"externalSecrets.keys={json.dumps(EVAL_KEYS)}")
WI_LABEL = "azure.workload.identity/use"
CLIENT_ID = "azure.workload.identity/client-id"


def labelled(docs: list[dict[str, Any]]) -> set[str]:
    return {
        d["metadata"]["labels"]["app.kubernetes.io/component"]
        for d, _ in pods(docs)
        if (d["spec"].get("template") or {}).get("metadata", {}).get("labels", {}).get(WI_LABEL) == "true"
    }


def test_workload_identity_labels_only_the_pods_that_call_azure() -> None:
    docs = render("azure", *AZURE_EVALS)
    assert labelled(docs) == {"api", "mcp-offers", "mcp-profile-kb"}
    no_search = render("azure", "--set", "azure.search.enabled=false")
    assert labelled(no_search) == {"api", "mcp-offers"}
    for name in ("default", "kind", "gke"):
        assert labelled(render(name)) == set()


def test_each_azure_pod_runs_as_an_account_with_its_own_identity() -> None:
    docs = render("azure")
    accounts = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ServiceAccount"}
    expected = {
        "-api": "oc-offer-copilot",
        "-mcp-offers": "oc-offer-copilot-mcp-offers",
        "-mcp-profile-kb": "oc-offer-copilot-mcp-profile-kb",
        "-mcp-tracker": "oc-offer-copilot-internal",
    }
    ids = set()
    for suffix, account in expected.items():
        spec = pod_spec(one(docs, "Deployment", suffix))
        assert spec["serviceAccountName"] == account and spec["automountServiceAccountToken"] is False
        annotations = accounts[account]["metadata"].get("annotations") or {}
        if suffix != "-mcp-tracker":
            ids.add(annotations[CLIENT_ID])
        else:
            assert CLIENT_ID not in annotations
    assert len(ids) == 3  # three identities, three sets of roles
    assert "oc-offer-copilot-mcp-profile-kb" not in {
        d["metadata"]["name"] for d in render("gke") if d["kind"] == "ServiceAccount"
    }


def test_the_backend_settings_follow_the_azure_switches() -> None:
    docs = render("azure")
    expected = {
        "MODEL_PROFILE": "azure",
        "MODEL_PROVIDERS": "azure",
        "AZURE_AI_ENDPOINT": "https://example-foundry.openai.azure.com/openai/v1/",
        "BLOB_STORE": "azure",
        "AZURE_STORAGE_ACCOUNT_URL": "https://examplecopilot.blob.core.windows.net",
        "AZURE_STORAGE_CONTAINER": "uploads",
        "RETRIEVAL_BACKEND": "azure_ai_search",
        "AZURE_SEARCH_ENDPOINT": "https://example-copilot.search.windows.net",
        "AZURE_SEARCH_INDEX": "offer-copilot-chunks",
        "DOCUMENT_PARSERS": "builtin,azure_document_intelligence",
        "AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT": "https://example-copilot-di.cognitiveservices.azure.com/",
    }
    # one credential each: the workload identity where the pod has one, else nothing that reaches the node's
    # managed identity through the instance metadata service
    credential = {
        "-api": "WorkloadIdentityCredential",
        "-mcp-offers": "WorkloadIdentityCredential",
        "-mcp-profile-kb": "WorkloadIdentityCredential",
        "-mcp-tracker": "EnvironmentCredential",
    }
    for suffix, cred in credential.items():
        spec = pod_spec(one(docs, "Deployment", suffix))
        main = next(c for c in spec["containers"] if c["name"] in ("api", "mcp"))
        env = env_of(main)
        assert {k: env.get(k) for k in expected} == expected, suffix
        assert env["AZURE_TOKEN_CREDENTIALS"] == cred, suffix
    only_blob = render(
        "default",
        "--set",
        "azure.blob.enabled=true",
        "--set",
        "azure.blob.accountUrl=https://a",
        "--set",
        "azure.blob.container=c",
    )
    env = env_of(api_container(only_blob))
    assert env["BLOB_STORE"] == "azure" and not {
        "RETRIEVAL_BACKEND",
        "DOCUMENT_PARSERS",
        "MODEL_PROVIDERS",
    } & set(env)
    for name in ("default", "kind", "gke"):
        assert not [
            k for k in env_of(api_container(render(name))) if k.startswith("AZURE_") or k == "BLOB_STORE"
        ]


def test_the_evals_job_keeps_local_backends_and_no_identity() -> None:
    """It runs its own database with the MCP servers in its pod: syncing it into the deployment's index would delete
    the real profile's chunks, and without an identity it must not reach the node's through the metadata service."""
    docs = render("azure", *AZURE_EVALS)
    job = one(docs, "CronJob", "-evals")
    container = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    env = env_of(container)
    assert (
        env["RETRIEVAL_BACKEND"] == "pg"
        and env["BLOB_STORE"] == "local"
        and env["DOCUMENT_PARSERS"] == "builtin"
    )
    assert not {"AZURE_SEARCH_ENDPOINT", "AZURE_SEARCH_INDEX", "AZURE_STORAGE_ACCOUNT_URL"} & set(env)
    assert env["AZURE_TOKEN_CREDENTIALS"] == "EnvironmentCredential"
    assert env["MODEL_PROVIDERS"] == "azure" and "AZURE_AI_API_KEY" in _secret_keys(container)
    labels = job["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    assert "azure.workload.identity/use" not in labels
    assert "AZURE_AI_API_KEY" not in _secret_keys(api_container(docs))  # the key is the job's own


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (("--set", "modelProfile=azure"), "azure.models.endpoint is required with modelProfile: azure"),
        (
            ("-f", str(CHART / "values-azure.yaml"), "--set", "azure.search.index="),
            "azure.search.index is required",
        ),
        (
            (
                "-f",
                str(CHART / "values-azure.yaml"),
                "--set",
                "evals.enabled=true",
                "--set",
                "evals.profile=cheap",
            ),
            "evals.profile must be azure",
        ),
        (
            (
                "-f",
                str(CHART / "values-azure.yaml"),
                "--set",
                "evals.enabled=true",
                "--set-json",
                "evals.providerKeys=[]",
            ),
            "add AZURE_AI_API_KEY to evals.providerKeys",
        ),
        (
            ("-f", str(CHART / "values-azure.yaml"), "--set", "evals.enabled=true"),
            "add it to externalSecrets.keys",
        ),
        (
            (
                "-f",
                str(CHART / "values-azure.yaml"),
                "--set-json",
                'secrets.providerKeys=["AZURE_AI_API_KEY"]',
            ),
            "would make the API call Foundry with the key instead of its workload identity",
        ),
    ],
)
def test_azure_settings_that_would_leak_or_delete_do_not_render(extra: tuple[str, ...], message: str) -> None:
    assert message in render_error(*extra)


@pytest.mark.parametrize(
    ("switch", "missing"),
    [
        ("azure.blob.enabled", "azure.blob.accountUrl"),
        ("azure.search.enabled", "azure.search.endpoint"),
        ("azure.documentIntelligence.enabled", "azure.documentIntelligence.endpoint"),
    ],
)
def test_a_switch_without_its_endpoint_does_not_render(switch: str, missing: str) -> None:
    assert missing in render_error("--set", f"{switch}=true")


def test_mcp_profile_kb_may_reach_azure_ai_search_over_https() -> None:
    docs = render("azure")
    kb = one(docs, "NetworkPolicy", "-mcp-profile-kb-egress")["spec"]["egress"]
    assert {"ports": [{"port": 443, "protocol": "TCP"}]} in kb
    tracker = one(docs, "NetworkPolicy", "-mcp-tracker-egress")["spec"]["egress"]
    assert all(443 not in [p["port"] for p in rule.get("ports", [])] for rule in tracker)
    no_search = render("azure", "--set", "azure.search.enabled=false")
    kb = one(no_search, "NetworkPolicy", "-mcp-profile-kb-egress")["spec"]["egress"]
    assert all(443 not in [p["port"] for p in rule.get("ports", [])] for rule in kb)  # the model is preloaded


def test_secrets_come_from_key_vault_with_workload_identity() -> None:
    docs = render("azure")
    store = one(docs, "SecretStore", "-azure")
    kv = store["spec"]["provider"]["azurekv"]
    assert kv == {
        "authType": "WorkloadIdentity",
        "vaultUrl": "https://example-copilot-kv.vault.azure.net/",
        "serviceAccountRef": {"name": "oc-offer-copilot-secrets"},
    }
    secret = one(docs, "ExternalSecret", "oc-offer-copilot")
    assert secret["spec"]["secretStoreRef"]["name"] == store["metadata"]["name"]
    remote = {d["secretKey"]: d["remoteRef"]["key"] for d in secret["spec"]["data"]}
    assert remote["DATABASE_URL"] == "offer-copilot-DATABASE-URL"
    assert all(re.fullmatch(r"[A-Za-z0-9-]{1,127}", k) for k in remote.values())  # Key Vault's naming rule
    accounts = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ServiceAccount"}
    assert CLIENT_ID in accounts["oc-offer-copilot-secrets"]["metadata"]["annotations"]
    assert not any(
        d["kind"] in POD_KINDS and pod_spec(d)["serviceAccountName"] == "oc-offer-copilot-secrets"
        for d in docs
    )
    gke = render("gke")
    assert one(gke, "SecretStore", "-gcp")["spec"]["provider"]["gcpsm"]["projectID"] == "example-project"
    assert "gcp or azure" in render_error(
        "-f", str(CHART / "values-gke.yaml"), "--set", "externalSecrets.provider=aws"
    )


def test_no_value_and_no_env_holds_an_azure_key() -> None:
    text = (CHART / "values-azure.yaml").read_text()
    assert not re.search(r"AccountKey=|SharedAccessSignature|sig=|[A-Za-z0-9+/]{40,}={0,2}", text)
    for doc, spec in pods(render("azure", *AZURE_EVALS)):
        for c in containers(spec):
            for e in c.get("env", []):
                if e["name"] in AZURE_KEYS or "KEY" in e["name"] or "SECRET" in e["name"]:
                    assert "value" not in e, f"{doc['metadata']['name']}: {e['name']} as a literal"


def test_the_deployers_role_covers_the_azure_overlay_too() -> None:
    """The AKS overlay renders no kind the GKE rendering lacks, so a deployer with the same Role can apply it."""
    every_gke = render(
        "gke", "--set", "evals.enabled=true", "--set", "networkPolicy.egress.databaseCidr=10.0.0.0/16"
    )
    azure = render("azure", *AZURE_EVALS)
    kinds = {(d["apiVersion"], d["kind"]) for d in azure}
    assert kinds <= {(d["apiVersion"], d["kind"]) for d in every_gke} | {("networking.k8s.io/v1", "Ingress")}
