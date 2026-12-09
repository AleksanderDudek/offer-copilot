"""GitHub workflows: the token is read-only unless a job says otherwise, and third-party actions run a pinned
commit, not a tag their owner can move (specs/011 review)."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.config import ROOT

WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
PINNED = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_job_has_explicit_token_permissions(path: Path) -> None:
    workflow = load(path)
    for name, job in workflow["jobs"].items():
        assert "permissions" in workflow or "permissions" in job, f"{path.name}:{name} gets the default token"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_third_party_actions_are_pinned_to_a_commit(path: Path) -> None:
    for step in steps(load(path)):
        uses = step.get("uses", "")
        if uses and not uses.startswith(("actions/", "./", "docker://")):
            assert PINNED.match(uses), f"{path.name}: {uses} is not pinned to a commit"


def test_the_pr_gate_runs_and_requires_the_golden_smoke_subset() -> None:
    """specs/012 AC1: eval-gate.yml runs exactly the ids of evals/baseline/golden-smoke.json on its profile."""
    smoke = json.loads((ROOT / "evals" / "baseline" / "golden-smoke.json").read_text(encoding="utf-8"))
    workflow = load(ROOT / ".github" / "workflows" / "eval-gate.yml")
    script = "\n".join(step.get("run", "") for step in steps(workflow))
    command = next(line for line in script.replace("\\\n", " ").splitlines() if "run_evals.py" in line)
    args = shlex.split(command)
    only = sorted(args[i + 1] for i, a in enumerate(args) if a == "--only")
    assert only == smoke["where"]["meta.only"]
    assert args[args.index("--profile") + 1] == smoke["where"]["meta.profile"]
    assert "--max-cost" in args
    assert "golden-smoke" in script and ',golden"' not in script


def test_evals_run_nightly_with_defaults_and_a_guarded_golden_step() -> None:
    """specs/012 AC9: schedule; keyless evals always; the golden set only with the key (a warning otherwise), at a
    default spend cap; a load smoke; no private results uploaded."""
    workflow = load(ROOT / ".github" / "workflows" / "evals.yml")
    triggers = workflow.get("on") or workflow.get(True)  # YAML 1.1 reads a bare `on` as True
    assert triggers["schedule"][0]["cron"].split()[:2] != ["*", "*"]
    assert "workflow_dispatch" in triggers
    env = workflow["env"]
    assert env["MAX_COST"] == "${{ inputs.max_cost || '3' }}"  # a scheduled run has no inputs
    assert env["PROFILE"] == "${{ inputs.profile || 'cheap' }}"
    jobs = workflow["jobs"]
    assert set(jobs) == {"offline", "golden", "load-smoke"}

    offline = "\n".join(s.get("run", "") for s in jobs["offline"]["steps"])
    for command in ("rag_ablation.py --mode retrieval", "injection_eval.py", "chunking_experiment.py"):
        assert command in offline
    assert "secrets." not in str(jobs["offline"])

    golden = jobs["golden"]["steps"]
    keyed = [s for s in golden if "secrets.ANTHROPIC_API_KEY" in str(s.get("env", {}))]
    assert keyed and all(
        s.get("id") == "key" or "steps.key.outputs.present == 'true'" in s.get("if", "") for s in keyed
    ), "a step that gets the key runs only when it is set"
    assert any("::warning::" in s.get("run", "") and "!= 'true'" in s.get("if", "") for s in golden)
    named = {s.get("name"): s for s in golden}
    assert named["Golden set (real models)"].get("continue-on-error") is True, "a report, not a gate"
    assert "!cancelled()" in named["Pipeline ablation (real models)"]["if"], (
        "runs even when the golden set missed"
    )
    golden_runs = "\n".join(s.get("run", "") for s in golden)
    assert '--max-cost "$MAX_COST"' in golden_runs and "--extractor rules" in golden_runs
    assert "secrets." not in str(workflow.get("env", {})), "no key at workflow level"

    load_runs = "\n".join(s.get("run", "") for s in jobs["load-smoke"]["steps"])
    assert "e2e_server.py --load" in load_runs and "loadtest/run.sh runs" in load_runs
    assert "::add-mask::" in load_runs

    for job in jobs.values():
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step["with"]["persist-credentials"] is False
            path = str((step.get("with") or {}).get("path", ""))
            assert "private" not in path and "evals/results/\n" not in path + "\n", path


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_input_or_event_text_is_spliced_into_a_shell_command(path: Path) -> None:
    for step in steps(load(path)):
        assert not re.search(r"\$\{\{\s*(inputs|github\.event)\.", step.get("run", "")), (
            path.name,
            step.get("run"),
        )


# specs/014 AC11: deploy.yml
DEPLOY = ROOT / ".github" / "workflows" / "deploy.yml"


def run_text(job: dict[str, Any]) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def condition(job: dict[str, Any]) -> str:
    return " ".join(str(job.get("if", "")).split())


def test_deploy_checks_run_on_every_pull_request_and_push_to_main() -> None:
    workflow = load(DEPLOY)
    triggers = workflow.get("on") or workflow.get(True)  # YAML 1.1 reads a bare `on` as True
    assert triggers["push"] == {"branches": ["main"]}
    assert "pull_request" in triggers
    assert not (triggers["pull_request"] or {}).get("paths"), "the checks run on every pull request"
    jobs = workflow["jobs"]
    for name in ("chart", "terraform", "scan"):
        assert "if" not in jobs[name], f"{name} always runs, so the staging job's needs are never skipped"
    assert "make helm-check" in run_text(jobs["chart"])
    assert jobs["chart"]["env"]["REQUIRE_HELM"] == "1"
    assert "make tf-check" in run_text(jobs["terraform"])
    scan = run_text(jobs["scan"])
    assert "-d deploy --config-file deploy/.checkov.yaml" in scan
    assert "config" in scan and "--ignorefile deploy/.trivyignore deploy/" in scan and "--exit-code 1" in scan
    assert "@sha256:" in workflow["env"]["TRIVY_IMAGE"], "trivy runs from an image pinned by digest"


def test_deploy_installs_the_tools_and_names_the_release_the_makefile_does() -> None:
    env = load(DEPLOY)["env"]
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    header = makefile.split("SHELL :=")[0]
    for key in ("HELM_VERSION", "KUBECONFORM_VERSION", "KIND_VERSION", "TERRAFORM_VERSION", "TFLINT_VERSION"):
        assert str(env[key]).removeprefix("v") in header, key
    for key in ("RELEASE", "NAMESPACE"):
        assert re.search(rf"^{key} \?= {re.escape(env[key])}$", makefile, re.M), key
    assert re.fullmatch(r"[0-9a-f]{64}", env["KUBECONFORM_SHA256"])


def test_kind_runs_on_pull_requests_that_change_what_runs_in_the_cluster() -> None:
    jobs = load(DEPLOY)["jobs"]
    assert condition(jobs["changes"]) == "github.event_name == 'pull_request'"
    kind = jobs["kind"]
    assert kind["needs"] == "changes"
    assert condition(kind) == "needs.changes.outputs.kind == 'true'"
    step = next(s for s in kind["steps"] if "make k8s-up" in s.get("run", ""))
    assert "--set embeddings.model=hash:256" in step["env"]["HELM_ARGS"], "no model download in CI"
    pattern = re.search(r"grep -qE '([^']+)'", run_text(jobs["changes"]))
    assert pattern
    touches = re.compile(pattern.group(1))
    for path in (
        "deploy/helm/offer-copilot/values.yaml",
        "Dockerfile",
        "app/main.py",
        "mcp_servers/offers/server.py",
        "config/models.yaml",
        "uv.lock",
        "scripts/migrate.py",
        ".github/workflows/deploy.yml",
    ):
        assert touches.search(path), path
    for path in ("docs/deploy.md", "README.md", "web/src/app/page.tsx", "tests/unit/test_workflows.py"):
        assert not touches.search(path), path
    # the index job reads data/ and the image ships prompts/: both change what runs in the cluster
    for path in ("data/profile/cv.md", "prompts/writing/v1.md"):
        assert touches.search(path), path
    runs = [s.get("run", "") for s in kind["steps"]]
    assert "make image-preload-check" in runs, "the image staging runs is built and used offline on a PR"
    assert runs.index("make image-preload-check") > next(i for i, r in enumerate(runs) if "make k8s-up" in r)


def test_the_tflint_ruleset_download_alone_gets_the_github_token() -> None:
    terraform = load(DEPLOY)["jobs"]["terraform"]
    with_token = [s for s in terraform["steps"] if "GITHUB_TOKEN" in (s.get("env") or {})]
    assert [s["run"] for s in with_token] == ["tflint --chdir=deploy/terraform/gcp --init"]
    check = next(s for s in terraform["steps"] if s.get("run") == "make tf-check")
    assert "env" not in check


def test_staging_deploys_main_keylessly_after_the_checks() -> None:
    jobs = load(DEPLOY)["jobs"]
    staging = jobs["staging"]
    when = condition(staging)
    assert "github.event_name == 'push'" in when and "github.ref == 'refs/heads/main'" in when
    assert "vars.GCP_WORKLOAD_IDENTITY_PROVIDER != ''" in when
    assert set(staging["needs"]) == {"chart", "terraform", "scan"}
    assert staging["environment"] == "staging"
    assert staging["concurrency"] == {"group": "deploy-staging", "cancel-in-progress": False}
    assert staging["permissions"] == {"contents": "read", "id-token": "write"}

    uses = {str(s.get("uses", "")).split("@")[0]: s for s in staging["steps"] if s.get("uses")}
    auth = uses["google-github-actions/auth"]["with"]
    assert {"workload_identity_provider", "service_account"} <= set(auth)
    assert "credentials_json" not in auth, "Workload Identity Federation, no service account key"
    assert uses["google-github-actions/get-gke-credentials"]["with"]["use_dns_based_endpoint"] is True

    runs = run_text(staging)
    assert "--build-arg PRELOAD_EMBEDDINGS=1" in runs, "values-gke.yaml sets embeddings.preloaded"
    helm = next(line for line in runs.replace("\\\n", " ").splitlines() if "helm upgrade" in line)
    for flag in (
        "--install",
        "--rollback-on-failure",
        "--wait",
        '--set image.tag="$GITHUB_SHA"',
        "values-gke.yaml",
    ):
        assert flag in helm, flag
    assert "--atomic" not in runs, "Helm 4 renamed it --rollback-on-failure"

    # Helm's release records hold the rendered values: in ConfigMaps, the deployer's Role needs no Secrets
    assert staging["env"]["HELM_DRIVER"] == "configmap"
    assert staging["env"]["RELEASE"] == "${{ vars.HELM_RELEASE }}"
    assert staging["env"]["NAMESPACE"] == "${{ vars.K8S_NAMESPACE }}"

    warning = jobs["staging-not-configured"]
    assert "vars.GCP_WORKLOAD_IDENTITY_PROVIDER == ''" in condition(warning)
    assert "::warning" in run_text(warning)
    assert warning["permissions"] == {}


def test_staging_builds_and_scans_the_image_before_any_credential_exists() -> None:
    staging = load(DEPLOY)["jobs"]["staging"]
    names = [str(s.get("uses") or s.get("run") or "") for s in staging["steps"]]

    def first(needle: str) -> int:
        return next(i for i, name in enumerate(names) if needle in name)

    auth = first("google-github-actions/auth")
    # the auth action writes gha-creds-*.json into the workspace: a later `docker build .` would copy it in
    assert first("docker build") < auth
    assert first("--severity CRITICAL") < auth
    assert first("docker build") < first("--severity CRITICAL")
    assert auth < first("docker login") < first("docker push") < first("helm upgrade")
    for ignore in (".dockerignore", ".gitignore"):
        assert "gha-creds-*.json" in (ROOT / ignore).read_text(encoding="utf-8").splitlines(), ignore


def test_staging_stops_early_when_a_repository_variable_is_missing() -> None:
    staging = load(DEPLOY)["jobs"]["staging"]
    check = next(s for s in staging["steps"] if "missing" in s.get("run", ""))
    assert staging["steps"].index(check) == 1, "right after checkout, before the build"
    listed = set(re.findall(r"[A-Z][A-Z_]+", check["run"].split("; do")[0]))
    required = {
        "GCP_PROJECT_ID",
        "GCP_DEPLOYER_SERVICE_ACCOUNT",
        "GKE_CLUSTER",
        "GKE_LOCATION",
        "IMAGE_REPOSITORY",
        "HELM_VALUES_GKE",
        "RELEASE",
        "NAMESPACE",
    }
    assert required <= listed
    env = {**staging["env"], **check["env"]}
    assert required <= set(env), "each name is set from a repository variable"
    assert "exit 1" in check["run"]


def test_ci_runs_trivy_from_the_image_pinned_by_digest() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    pinned = load(DEPLOY)["env"]["TRIVY_IMAGE"]
    assert "aquasec/trivy:latest" not in ci
    assert ci.count(pinned) == 2


def test_ci_audits_and_scans_the_optional_azure_extra() -> None:
    ci = load(ROOT / ".github" / "workflows" / "ci.yml")
    security = "\n".join(step.get("run", "") for step in ci["jobs"]["security"]["steps"])
    assert "uv export --frozen --no-dev --all-extras" in security  # pip-audit sees the Azure SDKs too
    docker = "\n".join(step.get("run", "") for step in ci["jobs"]["docker"]["steps"])
    assert "docker build --build-arg EXTRAS=azure -t offer-copilot:ci-azure ." in docker
    assert (
        "for image in offer-copilot:ci offer-copilot:ci-azure" in docker
        and '--ignore-unfixed "$image"' in docker
    )


def test_deploy_holds_no_stored_credential_and_only_staging_gets_an_oidc_token() -> None:
    workflow = load(DEPLOY)
    assert "secrets." not in DEPLOY.read_text(encoding="utf-8")
    assert workflow["permissions"] == {"contents": "read"}
    oidc = [name for name, job in workflow["jobs"].items() if (job.get("permissions") or {}).get("id-token")]
    assert oidc == ["staging"]
    for step in steps(workflow):
        if str(step.get("uses", "")).startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False
