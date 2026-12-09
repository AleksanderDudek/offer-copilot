# Keyless deploys from GitHub Actions (Workload Identity Federation): only the deploy workflow of this repository,
# run by a push to main in the staging environment, may act as the deployer. The deployer may push images, reach
# the cluster's control plane, and change the release's objects in its namespace (Kubernetes RBAC, output
# deployer_rbac); nothing else.
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "${var.name}-github"
  display_name              = "GitHub Actions"
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  #checkov:skip=CKV_GCP_125:The condition pins assertion.sub to repo:<repository>:environment:<environment>; checkov cannot resolve the variables, terraform test asserts the rendered condition.
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub OIDC"

  attribute_mapping = {
    "google.subject"          = "assertion.sub"
    "attribute.repository"    = "assertion.repository"
    "attribute.repository_id" = "assertion.repository_id"
    "attribute.ref"           = "assertion.ref"
    "attribute.environment"   = "assertion.environment"
  }

  # The subject pins repository and environment; the ref claim pins the branch (the job runs in an environment,
  # so the subject carries the environment instead of the ref)
  attribute_condition = join(" && ", [
    "assertion.sub == 'repo:${var.github_repository}:environment:${var.github_environment}'",
    "assertion.repository == '${var.github_repository}'",
    "assertion.repository_id == '${var.github_repository_id}'",
    "assertion.ref == 'refs/heads/main'",
    "assertion.environment == '${var.github_environment}'",
    # only .github/workflows/deploy.yml as it is on main, started by a push: no other workflow that enters the
    # environment (a manual dispatch, workflow_run, pull_request_target) gets the deployer
    "assertion.job_workflow_ref == '${var.github_repository}/.github/workflows/deploy.yml@refs/heads/main'",
    "assertion.event_name == 'push'",
  ])

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "deployer" {
  account_id   = "${var.name}-deployer"
  display_name = "Offer Copilot deployer (GitHub Actions)"
}

resource "google_service_account_iam_member" "deployer_federation" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.github.name}/attribute.repository_id/${var.github_repository_id}"
}

resource "google_artifact_registry_repository_iam_member" "deployer" {
  location   = google_artifact_registry_repository.app.location
  repository = google_artifact_registry_repository.app.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.deployer.member
}

# The deployer finds the cluster and connects through its DNS endpoint; IAM grants nothing inside the cluster.
# What it may change there comes from a Role in the release's namespace (output deployer_rbac, applied once by the
# operator): the kinds the chart renders and nothing else, no Secrets (Helm keeps its releases in ConfigMaps,
# HELM_DRIVER=configmap), no exec into pods, no other namespace.
resource "google_project_iam_custom_role" "deployer" {
  role_id     = "${replace(var.name, "-", "_")}_deployer"
  title       = "Offer Copilot deployer"
  description = "Get the GKE cluster and connect to its DNS endpoint; in-cluster rights come from Kubernetes RBAC."
  permissions = ["container.clusters.get", "container.clusters.connect"]
}

resource "google_project_iam_member" "deployer" {
  project = var.project_id
  role    = google_project_iam_custom_role.deployer.id
  member  = google_service_account.deployer.member
}
