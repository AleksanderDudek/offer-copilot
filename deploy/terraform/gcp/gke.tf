# GKE Autopilot: Google manages the nodes. Workload Identity, Shielded Nodes and Dataplane V2 (which enforces the
# chart's NetworkPolicies) are always on in Autopilot.
resource "google_container_cluster" "main" {
  #checkov:skip=CKV_GCP_12:NetworkPolicy is enforced by Dataplane V2, always on in Autopilot (checkov reads the Standard-cluster setting).
  #checkov:skip=CKV_GCP_20:There is no IP endpoint to restrict; the DNS endpoint admits only callers with IAM permission on the cluster.
  #checkov:skip=CKV_GCP_61:VPC flow logs are on for the subnet; intranode visibility is not a setting of Autopilot clusters.
  #checkov:skip=CKV_GCP_65:Google Groups for RBAC needs a Workspace domain; access is granted through IAM roles.
  #checkov:skip=CKV_GCP_66:Not enabled, it needs an attestation pipeline. The app image comes from this project's registry (immutable tags, scanned before the push); Valkey from Docker Hub, pinned by digest. A residual risk in docs/deploy.md.
  #checkov:skip=CKV_GCP_69:The GKE metadata server is always on in Autopilot (checkov reads the Standard node-pool setting).
  name             = var.name
  location         = var.region
  enable_autopilot = true
  network          = google_compute_network.main.id
  subnetwork       = google_compute_subnetwork.main.id
  resource_labels  = local.labels

  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }

  release_channel {
    channel = "REGULAR"
  }

  # Nodes run as their own service account (iam.tf), not the Compute Engine default with Editor on the project
  cluster_autoscaling {
    auto_provisioning_defaults {
      service_account = google_service_account.nodes.email
      oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    }
  }

  private_cluster_config {
    enable_private_nodes = true
  }

  # The pipeline (a GitHub-hosted runner) reaches the API server through Google's front end with IAM, so there is
  # no public IP endpoint to protect with an address list
  control_plane_endpoints_config {
    dns_endpoint_config {
      allow_external_traffic = true
    }
    ip_endpoints_config {
      enabled = false
    }
  }

  master_auth {
    client_certificate_config {
      issue_client_certificate = false
    }
  }

  deletion_protection = var.deletion_protection
  depends_on          = [google_project_service.apis]
}
