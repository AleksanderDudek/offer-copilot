"""specs/014: the Helm chart keeps its promises (AC1-AC7), checked on what `helm template` renders.

Needs `helm` (Helm 4); skipped without it unless REQUIRE_HELM=1, which CI's chart job sets. Schema validation
(kubeconform) runs in `make helm-check`, not here: it fetches schemas, and unit tests stay offline.
"""

from __future__ import annotations

import os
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


def test_gke_mounts_the_bucket_through_gcs_fuse_as_the_app_user() -> None:
    docs = render("gke")
    assert not [d for d in docs if d["kind"] == "PersistentVolumeClaim"]
    api = one(docs, "Deployment", "-api")
    assert api["spec"]["template"]["metadata"]["annotations"]["gke-gcsfuse/volumes"] == "true"
    volumes = {v["name"]: v for v in pod_spec(api)["volumes"]}
    for folder in ("profile", "uploads"):
        csi = volumes[f"data-{folder}"]["csi"]
        assert csi["driver"] == "gcsfuse.csi.storage.gke.io"
        options = csi["volumeAttributes"]["mountOptions"].split(",")
        assert f"only-dir={folder}" in options and "uid=1000" in options and "gid=1000" in options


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
# ... and names read by the scripts the jobs run
READ_BY = {
    "API_URL": "scripts/k8s_index.py",
    "INDEX_EXTRACTOR": "scripts/k8s_index.py",
    "INDEX_TIMEOUT_S": "scripts/k8s_index.py",
    "EVAL_RESULTS_DIR": "evals/common.py",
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

    fields = {f.upper() for f in (*Settings.model_fields, *AgentkitSettings.model_fields)}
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
        assert _secret_keys(pg) == {"POSTGRES_PASSWORD"}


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
    sa = one(docs, "ServiceAccount", "")
    assert store["spec"]["provider"]["gcpsm"]["auth"]["workloadIdentity"]["serviceAccountRef"] == {
        "name": sa["metadata"]["name"]
    }
    assert "iam.gke.io/gcp-service-account" in sa["metadata"]["annotations"]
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


def test_kind_postgres_creates_the_evals_database() -> None:
    docs = render("kind")
    init = one(docs, "ConfigMap", "-postgres-init")
    assert "CREATE DATABASE copilot_evals;" in init["data"]["10-evals-database.sql"]
    c = pod_spec(one(docs, "StatefulSet", "-postgres"))["containers"][0]
    assert {m["mountPath"]: m["readOnly"] for m in c["volumeMounts"] if m["name"] == "init"} == {
        "/docker-entrypoint-initdb.d": True
    }


def test_evals_inputs_cannot_reach_the_shell() -> None:
    assert "not a golden case id" in render_error(
        "--set", "evals.enabled=true", "--set", "evals.only[0]=x;rm -rf /"
    )
    assert "maxCostUsd" in render_error("--set", "evals.enabled=true", "--set", "evals.maxCostUsd=0")
