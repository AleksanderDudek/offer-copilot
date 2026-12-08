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
VALUES = {"default": (), "kind": ("values-kind.yaml",), "gke": ("values-gke.yaml",)}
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
    return [a for f in VALUES[name] for a in ("-f", str(CHART / f))]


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
                    assert "value" not in e and ref["key"] == e["name"], (doc["metadata"]["name"], e)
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
