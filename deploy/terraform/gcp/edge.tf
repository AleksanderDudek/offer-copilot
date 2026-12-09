# The load balancer's edge (the chart's ingress.gke.securityPolicy and sslPolicy). Cloud Armor keeps the admin
# endpoints off the internet (the index hook calls the API inside the cluster), bans an address that floods the
# app, and blocks the Log4Shell probe signatures; the SSL policy allows TLS 1.2 or later with modern ciphers.
resource "google_compute_security_policy" "edge" {
  name        = "${var.name}-edge"
  description = "Offer Copilot: admin paths in-cluster only, per-address rate ban"

  rule {
    description = "admin endpoints are called from inside the cluster only"
    action      = "deny(403)"
    priority    = 1000
    match {
      expr {
        expression = "request.path.urlDecode().lower().startsWith('/admin')"
      }
    }
  }

  rule {
    description = "Log4Shell probes"
    action      = "deny(403)"
    priority    = 1100
    match {
      expr {
        expression = "evaluatePreconfiguredExpr('cve-canary')"
      }
    }
  }

  rule {
    description = "an address over the limit is banned for 10 minutes"
    action      = "rate_based_ban"
    priority    = 2000
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
    rate_limit_options {
      conform_action   = "allow"
      exceed_action    = "deny(429)"
      enforce_on_key   = "IP"
      ban_duration_sec = 600
      rate_limit_threshold {
        count        = var.edge_requests_per_minute
        interval_sec = 60
      }
    }
  }

  rule {
    description = "everything else"
    action      = "allow"
    priority    = 2147483647
    match {
      versioned_expr = "SRC_IPS_V1"
      config {
        src_ip_ranges = ["*"]
      }
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_compute_ssl_policy" "edge" {
  name            = "${var.name}-tls"
  profile         = "MODERN"
  min_tls_version = "TLS_1_2"
  depends_on      = [google_project_service.apis]
}
