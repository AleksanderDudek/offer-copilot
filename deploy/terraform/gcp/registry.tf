resource "google_artifact_registry_repository" "app" {
  #checkov:skip=CKV_GCP_84:Google-managed encryption; no secret enters an image (.dockerignore, and the deploy job builds before it authenticates).
  location      = var.region
  repository_id = var.name
  format        = "DOCKER"
  description   = "Offer Copilot images, tagged with the commit SHA by the deploy workflow"
  labels        = local.labels

  docker_config {
    immutable_tags = true
  }

  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 20
    }
  }

  cleanup_policies {
    id     = "delete-old"
    action = "DELETE"
    condition {
      tag_state  = "ANY"
      older_than = "2592000s"
    }
  }

  depends_on = [google_project_service.apis]
}
