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
import yaml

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
    for target in ("k8s-up", "k8s-smoke", "k8s-down", "helm-check", "tf-check", "image-preload-check"):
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
        "deploy/kind/.evals-password",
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
    (tmp_path / ".env").write_text(
        "export ANTHROPIC_API_KEY='sk-ant-fake-provider-key'\r\nOTHER=x\n"  # `export` and CRLF are accepted
    )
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
        for name in (".api-key", ".admin-token", ".mcp-token", ".postgres-password", ".evals-password")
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
    evals = stored[".evals-password"]
    # the evals job's own user: it cannot reach the app's database (the chart's Postgres init revokes CONNECT)
    assert (
        env_lines["EVAL_DATABASE_URL"]
        == f"postgresql://copilot_evals:{evals}@offer-copilot-postgres:5432/copilot_evals"
    )
    assert env_lines["POSTGRES_EVALS_PASSWORD"] == evals and evals != pg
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


def test_the_smoke_test_accepts_only_a_healthy_api_and_a_dropped_connection() -> None:
    smoke = (KIND / "smoke.sh").read_text()
    assert 'if h["status"] != "ok": problems.append' in smoke
    # a policy drops the packets, so the probe times out; a refusal or a DNS failure would prove nothing
    blocked = re.findall(r"^\s*(\*[^)]*BLOCKED[^)]*)\)", smoke, re.M)
    assert blocked == ['*"BLOCKED TimeoutError"*']


FAKE_TOOL = """#!/usr/bin/env python3
import json, os, sys
name = os.path.basename(sys.argv[0])
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps([name, *sys.argv[1:]]) + "\\n")
if not sys.stdin.isatty():
    sys.stdin.read()
fail = os.environ.get("FAKE_FAIL", "")
if fail and " ".join([name, *sys.argv[1:]]).startswith(fail):
    sys.exit(1)
if name == "docker" and sys.argv[1:3] == ["image", "inspect"]:
    print("sha256:" + "ab" * 32)
if name == "kind" and sys.argv[1:3] == ["get", "clusters"]:
    print("offer-copilot")
"""


def run_make(tmp_path: Path, target: str, fail: str) -> tuple[int, list[list[str]]]:
    """Run a Makefile target with fake tools that record their calls; the call starting with `fail` fails."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for tool in ("docker", "kind", "kubectl", "helm", "kubeconform", "uv"):
        (bin_dir / tool).write_text(FAKE_TOOL)
        (bin_dir / tool).chmod(0o755)
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "HOME": str(tmp_path),
        "FAKE_LOG": str(log),
        "FAKE_FAIL": fail,
    }
    out = subprocess.run(
        ["make", "--no-print-directory", "-C", str(ROOT), target],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return out.returncode, calls


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_helm_check_stops_at_the_first_failing_lint(tmp_path: Path) -> None:
    # make 3.81 (macOS) ignores .SHELLFLAGS: without $(STRICT) the loop would go on and the target pass
    code, calls = run_make(tmp_path, "helm-check", fail="helm lint")
    assert code != 0
    assert [c[:2] for c in calls if c[0] == "helm"] == [["helm", "lint"]]


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_k8s_up_stops_when_loading_the_image_fails(tmp_path: Path) -> None:
    code, calls = run_make(tmp_path, "k8s-up", fail="kind load")
    assert code != 0
    assert not [c for c in calls if c[0] == "helm"], "the chart is not installed after a failed step"


def test_helm_check_renders_every_values_overlay() -> None:
    """specs/015 T7: each values-*.yaml next to the chart is linted and validated, the Azure overlay included."""
    loop = re.search(r'for values in "" ([^;]+); do', recipe("helm-check"))
    assert loop, "helm-check loops over the overlays"
    overlays = sorted(p.name for p in (ROOT / "deploy" / "helm" / "offer-copilot").glob("values-*.yaml"))
    assert "values-azure.yaml" in overlays
    assert sorted(loop.group(1).split()) == overlays


def test_helm_check_syncs_the_evals_key_for_the_azure_overlay() -> None:
    """helm-check switches the evals job on for every overlay. The AKS overlay leaves the job's key out of the vault
    sync (the job is off there) and the chart refuses the job without it, so the check adds the key, as the chart
    tests do (test_helm_chart.AZURE_EVALS)."""
    keys = re.search(r"^AZURE_EVALS_KEYS := (\[.+\])$", MAKEFILE, re.M)
    assert keys, "the Makefile names the keys the Azure overlay syncs with the evals job on"
    check = recipe("helm-check")
    assert 'if [ "$$values" = values-azure.yaml ]' in check
    assert "--set-json 'externalSecrets.keys=$(AZURE_EVALS_KEYS)'" in check
    overlay = yaml.safe_load((ROOT / "deploy" / "helm" / "offer-copilot" / "values-azure.yaml").read_text())
    assert json.loads(keys.group(1)) == [*overlay["externalSecrets"]["keys"], "AZURE_AI_API_KEY"]


def test_the_image_installs_optional_extras_only_when_asked() -> None:
    """specs/015 T7: `--build-arg EXTRAS=azure` adds the Azure SDKs; the default image has none."""
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert re.search(r'^ARG EXTRAS=""$', dockerfile, re.M)
    syncs = re.findall(r"^\s*uv sync .*$", dockerfile, re.M)
    assert len(syncs) == 2 and all(line.rstrip().endswith("$extras") for line in syncs)
    assert (
        dockerfile.count("for e in $(echo \"$EXTRAS\" | tr ',' ' '); do extras=\"$extras --extra $e\"; done")
        == 2
    )


def test_compose_passes_extras_to_the_build() -> None:
    compose = (ROOT / "docker-compose.yml").read_text()
    assert re.search(r"^\s+EXTRAS: \$\{EXTRAS:-\}", compose, re.M)
