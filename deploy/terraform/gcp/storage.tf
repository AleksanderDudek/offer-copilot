# Profile documents and offer uploads (the chart's persistence.mode=gcsfuse: profile/ and uploads/ folders)
resource "google_storage_bucket" "files" {
  #checkov:skip=CKV_GCP_62:Access logs of a bucket that only the app's own service account reads; Cloud Audit Logs record data access instead.
  name                        = "${var.project_id}-${var.name}-files"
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
