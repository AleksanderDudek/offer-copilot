# The nodes' identity: GKE's predefined node role (logs, metrics) and image pulls from this repository only
resource "google_service_account" "nodes" {
  account_id   = "${var.name}-nodes"
  display_name = "Offer Copilot GKE nodes"
}

resource "google_project_iam_member" "nodes" {
  project = var.project_id
  role    = "roles/container.defaultNodeServiceAccount"
  member  = google_service_account.nodes.member
}

resource "google_artifact_registry_repository_iam_member" "nodes" {
  location   = google_artifact_registry_repository.app.location
  repository = google_artifact_registry_repository.app.name
  role       = "roles/artifactregistry.reader"
  member     = google_service_account.nodes.member
}

# One Google identity per need (specs/014 AC6), each acted as by one of the chart's Kubernetes service accounts
# through Workload Identity (the chart's names, with fullnameOverride = var.name):
# - api (<name>): the profile and uploads buckets, read-write. It connects to Cloud SQL by private IP with a
#   password, so it needs no Cloud SQL role, and it reads its keys from the Kubernetes Secret, not Secret Manager.
# - offers (<name>-mcp-offers): the uploads bucket, read-only. mcp-offers parses untrusted pages and files.
# - secrets (<name>-secrets): reads the app's Secret Manager secrets. Only the SecretStore uses it; no pod does.
# Every other pod runs as <name>-internal, which has no Google identity.
resource "google_service_account" "api" {
  account_id   = "${var.name}-api"
  display_name = "Offer Copilot API (GKE Workload Identity)"
}

resource "google_service_account" "offers" {
  account_id   = "${var.name}-offers"
  display_name = "Offer Copilot mcp-offers (GKE Workload Identity)"
}

resource "google_service_account" "secrets" {
  account_id   = "${var.name}-secrets"
  display_name = "Offer Copilot External Secrets (GKE Workload Identity)"
}

resource "google_service_account_iam_member" "workload_identity" {
  for_each = {
    api     = { account = google_service_account.api.name, ksa = var.name }
    offers  = { account = google_service_account.offers.name, ksa = "${var.name}-mcp-offers" }
    secrets = { account = google_service_account.secrets.name, ksa = "${var.name}-secrets" }
  }
  service_account_id = each.value.account
  role               = "roles/iam.workloadIdentityUser"
  member             = format(local.k8s_principal, each.value.ksa)
}

resource "google_secret_manager_secret_iam_member" "secrets" {
  for_each  = google_secret_manager_secret.app
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.secrets.member
}

resource "google_storage_bucket_iam_member" "api" {
  for_each = google_storage_bucket.files
  bucket   = each.value.name
  role     = "roles/storage.objectUser"
  member   = google_service_account.api.member
}

resource "google_storage_bucket_iam_member" "offers" {
  bucket = google_storage_bucket.files["uploads"].name
  role   = "roles/storage.objectViewer"
  member = google_service_account.offers.member
}
