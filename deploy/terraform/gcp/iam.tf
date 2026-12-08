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

# The app's identity: the chart's Kubernetes service account acts as this Google service account (Workload
# Identity). It reads its own secrets and uses its bucket, nothing else; it connects to Cloud SQL by private IP
# with a password, so it needs no Cloud SQL role.
resource "google_service_account" "workload" {
  account_id   = "${var.name}-workload"
  display_name = "Offer Copilot workload (GKE Workload Identity)"
}

resource "google_service_account_iam_member" "workload_identity" {
  service_account_id = google_service_account.workload.name
  role               = "roles/iam.workloadIdentityUser"
  member             = local.workload_principal
}

resource "google_secret_manager_secret_iam_member" "workload" {
  for_each  = google_secret_manager_secret.app
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.workload.member
}

resource "google_storage_bucket_iam_member" "workload" {
  bucket = google_storage_bucket.files.name
  role   = "roles/storage.objectUser"
  member = google_service_account.workload.member
}
