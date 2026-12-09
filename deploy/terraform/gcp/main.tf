locals {
  labels = {
    app        = var.name
    managed-by = "terraform"
  }
  # A Kubernetes service account of the chart in its namespace, as an IAM principal (format with its name)
  k8s_principal = "serviceAccount:${var.project_id}.svc.id.goog[${var.namespace}/%s]"
  # Google front ends: the load balancer's health checks and proxied requests come from these ranges
  google_front_ends = ["130.211.0.0/22", "35.191.0.0/16"]
  # The pipeline pushes the app image here, tagged with the commit SHA
  image_repository = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.app.repository_id}/offer-copilot"
}

resource "google_project_service" "apis" {
  for_each = toset([
    "artifactregistry.googleapis.com",
    "compute.googleapis.com",
    "container.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "secretmanager.googleapis.com",
    "servicenetworking.googleapis.com",
    "sqladmin.googleapis.com",
    "sts.googleapis.com",
  ])
  service            = each.value
  disable_on_destroy = false
}
