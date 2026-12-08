"""specs/014 AC9: the kind targets, the scripts they call, and what stays out of git, images and command lines."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = (ROOT / "Makefile").read_text()
KIND = ROOT / "deploy" / "kind"


def recipe(target: str) -> str:
    """The recipe lines of one Makefile target (tab-indented lines after `target:`)."""
    match = re.search(rf"^{re.escape(target)}:.*\n((?:\t.*\n?)*)", MAKEFILE, re.M)
    assert match, f"no target {target}"
    return match.group(1)


def test_the_kubernetes_targets_exist_and_are_phony() -> None:
    phony = re.search(r"^\.PHONY:(.*)$", MAKEFILE, re.M)
    assert phony
    for target in ("k8s-up", "k8s-smoke", "k8s-down", "helm-check", "tf-check"):
        assert recipe(target).strip(), target
        assert target in phony.group(1).split(), target


def test_tf_check_never_touches_a_real_backend_or_cloud() -> None:
    check = recipe("tf-check")
    for step in ("fmt -check -recursive", "validate", " test", "tflint", "test_terraform_contract.py"):
        assert step in check, step
    assert "init -backend=false" in check
    assert "-lockfile=readonly" in check
    for forbidden in ("apply", "plan", "destroy", "import"):
        assert not re.search(rf"terraform[^\n]* {forbidden}\b", check), forbidden


def test_k8s_up_builds_loads_installs_and_smokes() -> None:
    up = recipe("k8s-up")
    assert "kind create cluster" in up and "deploy/kind/cluster.yaml" in up and "$(KIND_NODE_IMAGE)" in up
    assert "docker build" in up and "kind load docker-image" in up
    assert "deploy/kind/secrets.sh" in up
    assert (
        "helm upgrade --install" in up
        and "values-kind.yaml" in up
        and "--wait" in up
        and "$(HELM_ARGS)" in up
    )
    assert "k8s-smoke" in up
    assert "deploy/kind/smoke.sh" in recipe("k8s-smoke")
    assert "kind delete cluster" in recipe("k8s-down")
    for script in ("secrets.sh", "smoke.sh"):
        mode = (KIND / script).stat().st_mode
        assert mode & stat.S_IXUSR, f"{script} is not executable"


def test_the_kind_node_and_the_validated_kubernetes_version_match() -> None:
    image = re.search(r"^KIND_NODE_IMAGE \?= (kindest/node:v([\d.]+)@sha256:[0-9a-f]{64})$", MAKEFILE, re.M)
    assert image, "the kind node image is pinned by version and digest"
    version = re.search(r"^K8S_VERSION \?= ([\d.]+)$", MAKEFILE, re.M)
    assert version and version.group(1) == image.group(2)
    check = recipe("helm-check")
    assert "kubeconform -strict" in check and "$(K8S_VERSION)" in check and "$(SCHEMAS)" in check
    assert "sync_chart_config.py --check" in check and "REQUIRE_HELM=1" in check


@pytest.mark.parametrize(
    "path",
    [
        "deploy/kind/.api-key",
        "deploy/kind/.admin-token",
        "deploy/kind/.mcp-token",
        "deploy/kind/.postgres-password",
        "deploy/terraform/gcp/.terraform/providers.lock",
        "deploy/terraform/gcp/terraform.tfstate",
        "deploy/terraform/gcp/terraform.tfstate.backup",
    ],
)
def test_generated_secrets_and_terraform_state_are_ignored_by_git(path: str) -> None:
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT, check=False).returncode == 0, path


def test_generated_secrets_and_terraform_state_stay_out_of_the_image() -> None:
    patterns = {line.strip() for line in (ROOT / ".dockerignore").read_text().splitlines()}
    assert {"deploy/kind/.*", "**/.terraform", "**/*.tfstate", "**/*.tfstate.*"} <= patterns


FAKE_KUBECTL = """#!/usr/bin/env python3
import json, os, sys
entry = {"argv": sys.argv[1:]}
for arg in sys.argv[1:]:
    if arg.startswith("--from-env-file="):
        with open(arg.split("=", 1)[1]) as f:
            entry["env_file"] = f.read()
if "apply" in sys.argv:
    entry["stdin"] = sys.stdin.read()
else:
    print("kind: Secret")
with open(os.environ["FAKE_KUBECTL_LOG"], "a") as f:
    f.write(json.dumps(entry) + "\\n")
"""


def run_secrets(tmp_path: Path) -> tuple[subprocess.CompletedProcess[str], list[dict[str, object]], Path]:
    """deploy/kind/secrets.sh copied into a scratch tree with a fake kubectl that records its arguments."""
    kind = tmp_path / "deploy" / "kind"
    kind.mkdir(parents=True, exist_ok=True)
    shutil.copy2(KIND / "secrets.sh", kind / "secrets.sh")
    (tmp_path / ".env").write_text("ANTHROPIC_API_KEY='sk-ant-fake-provider-key'\nOTHER=x\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "kubectl").write_text(FAKE_KUBECTL)
    (bin_dir / "kubectl").chmod(0o755)
    log = tmp_path / "kubectl.log"
    log.unlink(missing_ok=True)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_KUBECTL_LOG": str(log),
        "CONTEXT": "kind-test",
        "NAMESPACE": "copilot",
        "FULLNAME": "offer-copilot",
    }
    out = subprocess.run(
        ["bash", str(kind / "secrets.sh")], env=env, capture_output=True, text=True, check=False, timeout=60
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return out, calls, kind


@pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("python3") is None, reason="needs bash and python3"
)
def test_secrets_sh_keeps_every_value_off_command_lines_and_output(tmp_path: Path) -> None:
    out, calls, kind = run_secrets(tmp_path)
    assert out.returncode == 0, out.stderr
    stored = {
        name: (kind / name).read_text().strip()
        for name in (".api-key", ".admin-token", ".mcp-token", ".postgres-password")
    }
    for name in stored:
        assert stat.S_IMODE((kind / name).stat().st_mode) == 0o600, name
        assert len(stored[name]) >= 32, name
    (create,) = [c for c in calls if "create" in c["argv"]]
    (apply,) = [c for c in calls if "apply" in c["argv"]]
    assert "--server-side" in apply["argv"]  # no last-applied annotation with a copy of the data
    env_lines = dict(line.split("=", 1) for line in str(create["env_file"]).splitlines())
    assert env_lines["API_KEYS"] == f"kind:{stored['.api-key']}"
    assert env_lines["ADMIN_TOKEN"] == stored[".admin-token"]
    assert env_lines["MCP_AUTH_TOKEN"] == stored[".mcp-token"]
    pg = stored[".postgres-password"]
    assert env_lines["DATABASE_URL"] == f"postgresql://copilot:{pg}@offer-copilot-postgres:5432/copilot"
    assert env_lines["EVAL_DATABASE_URL"].endswith("/copilot_evals")
    assert env_lines["ANTHROPIC_API_KEY"] == "sk-ant-fake-provider-key"
    assert "OTHER" not in env_lines and "OPENAI_API_KEY" not in env_lines
    secrets = [*stored.values(), "sk-ant-fake-provider-key"]
    for call in calls:
        for value in secrets:
            assert all(value not in arg for arg in call["argv"]), "a secret value reached a command line"
    for value in secrets:
        assert value not in out.stdout + out.stderr

    again, _, _ = run_secrets(tmp_path)  # a second run reuses the stored values
    assert again.returncode == 0
    assert {name: (kind / name).read_text().strip() for name in stored} == stored


def test_the_smoke_test_sends_the_key_from_a_file() -> None:
    smoke = (KIND / "smoke.sh").read_text()
    assert "-H @<(" in smoke and ".api-key" in smoke
    assert "X-API-Key" in smoke
    assert not re.search(r"echo[^\n]*api-key", smoke)
