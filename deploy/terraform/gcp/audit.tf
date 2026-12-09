# Data Access audit logs (off by default) for the two services that hold the user's data and the app's keys: who
# read or wrote a file or a secret. This resource is authoritative for these services' audit settings in the
# project: it replaces any exemptions set elsewhere for them.
resource "google_project_iam_audit_config" "data_access" {
  for_each = toset(["storage.googleapis.com", "secretmanager.googleapis.com"])
  project  = var.project_id
  service  = each.value

  audit_log_config {
    log_type = "ADMIN_READ" # reads of metadata and IAM policies (listing buckets, secrets)
  }
  audit_log_config {
    log_type = "DATA_READ"
  }
  audit_log_config {
    log_type = "DATA_WRITE"
  }
}
