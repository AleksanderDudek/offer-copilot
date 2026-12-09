# Postgres 16 with a private address only. No users here: the operator sets the password and writes DATABASE_URL
# and EVAL_DATABASE_URL into Secret Manager, so no secret value is ever in the Terraform state (docs/deploy.md).
# The pgvector extension is created by the app's migrations.
resource "google_sql_database_instance" "main" {
  #checkov:skip=CKV2_GCP_13:log_duration would log every statement's time; slow queries are visible in Query Insights.
  #checkov:skip=CKV_GCP_6:ssl_mode ENCRYPTED_ONLY refuses connections without TLS; client certificates would add certificate distribution inside a private network.
  #checkov:skip=CKV_GCP_79:Postgres 16 matches the pgvector image used locally, in CI and on kind; the major version is upgraded everywhere at once.
  name                = "${var.name}-pg"
  database_version    = "POSTGRES_16"
  region              = var.region
  deletion_protection = var.deletion_protection

  settings {
    tier                        = var.db_tier
    edition                     = "ENTERPRISE"
    availability_type           = var.db_high_availability ? "REGIONAL" : "ZONAL"
    deletion_protection_enabled = var.deletion_protection
    user_labels                 = local.labels

    ip_configuration {
      ipv4_enabled    = false
      private_network = google_compute_network.main.id
      ssl_mode        = "ENCRYPTED_ONLY"
      # a CA of this instance alone: the chart's verify-ca (helm_values: database.serverCaCert) then accepts no
      # other Cloud SQL server's certificate, as a shared regional CA would
      server_ca_mode = "GOOGLE_MANAGED_INTERNAL_CA"
    }

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
      start_time                     = "02:00"
      transaction_log_retention_days = 7

      backup_retention_settings {
        retained_backups = 14
      }
    }

    insights_config {
      query_insights_enabled = true
    }

    maintenance_window {
      day  = 7
      hour = 3
    }

    database_flags {
      name  = "log_checkpoints"
      value = "on"
    }
    database_flags {
      name  = "log_connections"
      value = "on"
    }
    database_flags {
      name  = "log_disconnections"
      value = "on"
    }
    database_flags {
      name  = "log_lock_waits"
      value = "on"
    }
    database_flags {
      name  = "log_temp_files"
      value = "0"
    }
    database_flags {
      name  = "log_min_duration_statement"
      value = "-1"
    }
    database_flags {
      name  = "log_min_messages"
      value = "error"
    }
    database_flags {
      name  = "log_min_error_statement"
      value = "error"
    }
    database_flags {
      name  = "log_error_verbosity"
      value = "default"
    }
    database_flags {
      name  = "log_hostname"
      value = "on"
    }
    # schema changes only (the migrations): "mod" or "all" would write the user's data into the logs
    database_flags {
      name  = "log_statement"
      value = "ddl"
    }
    database_flags {
      name  = "cloudsql.enable_pgaudit"
      value = "on"
    }
    # role changes and schema changes (the extension itself is created once, docs/deploy.md)
    database_flags {
      name  = "pgaudit.log"
      value = "role,ddl"
    }
  }

  depends_on = [google_service_networking_connection.private_services]
}

resource "google_sql_database" "app" {
  name     = "copilot"
  instance = google_sql_database_instance.main.name
}

# The nightly evaluations' own database (the chart's evals CronJob, EVAL_DATABASE_URL)
resource "google_sql_database" "evals" {
  name     = "copilot_evals"
  instance = google_sql_database_instance.main.name
}
