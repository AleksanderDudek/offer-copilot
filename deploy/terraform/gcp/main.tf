locals {
  labels = {
    app        = var.name
    managed-by = "terraform"
  }
  # The chart's Kubernetes service account (release name = var.name) in its namespace
  workload_principal = "serviceAccount:${var.project_id}.svc.id.goog[${var.namespace}/${var.name}]"
  # Google front ends: the load balancer's health checks and proxied requests come from these ranges
  google_front_ends = ["130.211.0.0/22", "35.191.0.0/16"]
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
