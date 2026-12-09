# Profile documents and offer uploads, one bucket each (the chart's persistence.gcsfuse.buckets), so mcp-offers
# may read uploads without seeing the profile
resource "google_storage_bucket" "files" {
  #checkov:skip=CKV_GCP_62:Usage logs duplicate Cloud Audit Logs, whose Data Access logs are on for Cloud Storage (audit.tf).
  for_each                    = toset(["profile", "uploads"])
  name                        = "${var.project_id}-${var.name}-${each.key}"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  labels                      = local.labels

  versioning {
    enabled = true
  }

  # an overwritten or deleted file stays recoverable for 30 days
  lifecycle_rule {
    condition {
      days_since_noncurrent_time = 30
    }
    action {
      type = "Delete"
    }
  }
}
