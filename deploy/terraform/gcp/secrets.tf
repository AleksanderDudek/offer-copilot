# One Secret Manager secret per key the chart maps (externalSecrets.keys, plus EVAL_DATABASE_URL), created empty:
# the operator adds the versions (docs/deploy.md), so no secret value is ever in the Terraform state.
resource "google_secret_manager_secret" "app" {
  for_each  = toset(var.secret_keys)
  secret_id = "${var.name}-${each.value}"
  labels    = local.labels

  replication {
    user_managed {
      replicas {
        location = var.region
      }
    }
  }

  depends_on = [google_project_service.apis]
}
