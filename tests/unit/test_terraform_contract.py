"""specs/014 AC10: the Terraform module and the Helm chart agree, and the module keeps its own promises.

Plain text checks on the .tf files (no Terraform needed); `terraform test` (deploy/terraform/gcp/tests) checks
what the module plans, with mock providers, in `make tf-check` and CI's terraform job.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "deploy" / "terraform" / "gcp"
VALUES = ROOT / "deploy" / "helm" / "offer-copilot" / "values.yaml"
MAKEFILE = ROOT / "Makefile"
# Synced only when the evals CronJob is on (templates/externalsecret.yaml), so not in externalSecrets.keys
EVAL_KEY = "EVAL_DATABASE_URL"
# The values the module's `helm_values` output sets, as paths into the chart's values.yaml
HELM_VALUE_PATHS = [
    ("image", "repository"),
    ("fullnameOverride",),
    ("serviceAccount", "annotations"),
    ("serviceAccount", "offers", "annotations"),
    ("persistence", "gcsfuse", "buckets"),
    ("database", "serverCaCert"),
    ("networkPolicy", "egress", "databaseCidr"),
    ("api", "forwardedAllowIps"),
    ("ingress", "host"),
    ("ingress", "gke", "staticIpName"),
    ("ingress", "gke", "securityPolicy"),
    ("ingress", "gke", "sslPolicy"),
    ("externalSecrets", "prefix"),
    ("externalSecrets", "gcp", "projectID"),
    ("externalSecrets", "serviceAccount", "annotations"),
    ("externalSecrets", "keys"),
]
HELPERS = ROOT / "deploy" / "helm" / "offer-copilot" / "templates" / "_helpers.tpl"


def _tf() -> dict[str, str]:
    return {path.name: path.read_text() for path in sorted(MODULE.glob("*.tf"))}


def _all_tf() -> str:
    return "\n".join(_tf().values())


def _variable_default(name: str) -> str:
    match = re.search(rf'variable "{name}" \{{(.*?)\n\}}', _all_tf(), re.S)
    assert match, f"variable {name} not found"
    default = re.search(r"^\s*default\s*=\s*(.+)$", match.group(1), re.M)
    assert default, f"variable {name} has no default"
    return default.group(1).strip()


def _values() -> dict[str, Any]:
    loaded = yaml.safe_load(VALUES.read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_secret_keys_are_the_charts_external_secret_keys_plus_the_eval_database() -> None:
    terraform_keys = re.findall(r'"([A-Z0-9_]+)"', _variable_default("secret_keys"))
    chart_keys = _values()["externalSecrets"]["keys"]
    assert terraform_keys == [*chart_keys, EVAL_KEY]


def test_helm_values_output_sets_only_keys_the_chart_has() -> None:
    values = _values()
    for path in HELM_VALUE_PATHS:
        node: Any = values
        for key in path:
            assert isinstance(node, dict) and key in node, f"values.yaml has no {'.'.join(path)}"
            node = node[key]
    output = re.search(r'output "helm_values" \{(.*?)\n\}', _tf()["outputs.tf"], re.S)
    assert output
    for path in HELM_VALUE_PATHS:
        assert re.search(rf"\b{path[-1]}\b", output.group(1)), f"helm_values does not set {'.'.join(path)}"


def test_workload_identity_names_the_service_account_the_makefile_installs() -> None:
    # The chart's service account is the release's fullname; with release name = chart name that is the release
    makefile = MAKEFILE.read_text()
    release = re.search(r"^RELEASE \?= (\S+)$", makefile, re.M)
    namespace = re.search(r"^NAMESPACE \?= (\S+)$", makefile, re.M)
    assert release and namespace
    assert _variable_default("name") == f'"{release.group(1)}"'
    assert _variable_default("namespace") == f'"{namespace.group(1)}"'
    assert "svc.id.goog[${var.namespace}/%s]" in _tf()["main.tf"]


def test_each_google_identity_is_bound_to_the_service_account_the_chart_names() -> None:
    # helm_values sets fullnameOverride = var.name, so the chart's names are var.name plus its suffixes
    assert re.search(r"^\s*fullnameOverride\s*=\s*var\.name$", _tf()["outputs.tf"], re.M)
    helpers = HELPERS.read_text()
    suffixes = {
        name: re.search(rf'define "oc\.serviceAccountName\.{name}".*?printf "%s(-[a-z-]+)"', helpers, re.S)
        for name in ("offers", "secrets")
    }
    bindings = re.search(r'"workload_identity" \{\s*for_each = \{(.*?)\n  \}', _tf()["iam.tf"], re.S)
    assert bindings
    ksas = dict(re.findall(r'(\w+)\s*=\s*\{[^\n]*ksa = ("[^"]*"|[\w.]+)', bindings.group(1)))
    assert ksas["api"] == "var.name"
    for name, suffix in suffixes.items():
        assert suffix, name
        assert ksas[name] == f'"${{var.name}}{suffix.group(1)}"', name
    # the internal account (the other pods) has no Google identity
    assert set(ksas) == {"api", "offers", "secrets"}


@pytest.mark.parametrize("resource", ["google_secret_manager_secret_version", "google_sql_user"])
def test_no_secret_value_ever_enters_the_terraform_state(resource: str) -> None:
    # Secret values and the database password are set by the operator (docs/deploy.md), never by Terraform
    assert f'resource "{resource}"' not in _all_tf()


def test_every_checkov_skip_has_a_reason() -> None:
    skips = re.findall(r"#checkov:skip=([A-Z0-9_]+)(?::(.*))?", _all_tf())
    assert skips
    for check, reason in skips:
        assert reason and len(reason.strip()) >= 20, f"{check} has no reason"


def test_no_service_account_keys_and_no_public_members() -> None:
    text = _all_tf()
    assert 'resource "google_service_account_key"' not in text
    assert "allUsers" not in text
    assert "allAuthenticatedUsers" not in text


def test_provider_lock_covers_linux_and_mac() -> None:
    lock = (MODULE / ".terraform.lock.hcl").read_text()
    assert 'provider "registry.terraform.io/hashicorp/google"' in lock
    # one h1: hash per platform locked with `terraform providers lock -platform=…`
    assert len(re.findall(r'"h1:', lock)) >= 3
