output "cluster" {
  description = "GKE cluster name and location (gcloud container clusters get-credentials --dns-endpoint)."
  value       = { name = google_container_cluster.main.name, location = google_container_cluster.main.location }
}

output "image_repository" {
  description = "Where the deploy workflow pushes the image."
  value       = local.image_repository
}

output "workload_identity_provider" {
  description = "GitHub variable GCP_WORKLOAD_IDENTITY_PROVIDER."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "deployer_service_account" {
  description = "GitHub variable GCP_DEPLOYER_SERVICE_ACCOUNT."
  value       = google_service_account.deployer.email
}

output "ingress_address" {
  description = "Point the app's DNS A record here."
  value       = google_compute_global_address.ingress.address
}

output "secret_prefix" {
  description = "Secret Manager ids are <prefix><KEY> (externalSecrets.prefix)."
  value       = "${var.name}-"
}

output "secret_ids" {
  description = "Secret Manager secrets to fill (gcloud secrets versions add <id> --data-file=-)."
  value       = sort([for s in google_secret_manager_secret.app : s.secret_id])
}

output "database" {
  description = "Cloud SQL instance (private IP) and its databases; build DATABASE_URL and EVAL_DATABASE_URL from these."
  value = {
    instance   = google_sql_database_instance.main.name
    private_ip = google_sql_database_instance.main.private_ip_address
    databases  = [google_sql_database.app.name, google_sql_database.evals.name]
  }
}

output "helm_values" {
  description = "Values for helm -f, after values-gke.yaml (GitHub variable HELM_VALUES_GKE)."
  value = yamlencode({
    image = { repository = local.image_repository }
    # the chart's names then match the Workload Identity bindings (iam.tf), whatever the release is called
    fullnameOverride = var.name
    serviceAccount = {
      annotations = { "iam.gke.io/gcp-service-account" = google_service_account.api.email }
      offers      = { annotations = { "iam.gke.io/gcp-service-account" = google_service_account.offers.email } }
    }
    persistence = { gcsfuse = { buckets = { for k, b in google_storage_bucket.files : k => b.name } } }
    # connections check Cloud SQL's server certificate; the MCP servers' egress reaches the database's range only
    # (the provider marks the whole server_ca_cert block sensitive; a CA certificate is public)
    database      = { serverCaCert = nonsensitive(google_sql_database_instance.main.server_ca_cert[0].cert) }
    networkPolicy = { egress = { databaseCidr = "${google_compute_global_address.private_services.address}/${google_compute_global_address.private_services.prefix_length}" } }
    api           = { forwardedAllowIps = join(",", concat(local.google_front_ends, [google_compute_global_address.ingress.address])) }
    ingress = {
      host = var.host
      gke = {
        staticIpName   = google_compute_global_address.ingress.name
        securityPolicy = google_compute_security_policy.edge.name
        sslPolicy      = google_compute_ssl_policy.edge.name
      }
    }
    externalSecrets = {
      prefix         = "${var.name}-"
      gcp            = { projectID = var.project_id }
      serviceAccount = { annotations = { "iam.gke.io/gcp-service-account" = google_service_account.secrets.email } }
      keys           = [for k in var.secret_keys : k if k != "EVAL_DATABASE_URL"]
    }
  })
}

output "github_variables" {
  description = "Repository variables for .github/workflows/deploy.yml (a job's `if` cannot read environment variables)."
  value = {
    GCP_PROJECT_ID                 = var.project_id
    GCP_WORKLOAD_IDENTITY_PROVIDER = google_iam_workload_identity_pool_provider.github.name
    GCP_DEPLOYER_SERVICE_ACCOUNT   = google_service_account.deployer.email
    GKE_CLUSTER                    = google_container_cluster.main.name
    GKE_LOCATION                   = google_container_cluster.main.location
    IMAGE_REPOSITORY               = local.image_repository
    HELM_RELEASE                   = var.name
    K8S_NAMESPACE                  = var.namespace
  }
}

output "deployer_rbac" {
  description = "The deployer's Role and RoleBinding in the namespace: terraform output -raw deployer_rbac | kubectl apply -f -"
  value = templatefile("${path.module}/templates/deployer-rbac.yaml.tftpl", {
    name      = var.name
    namespace = var.namespace
    deployer  = google_service_account.deployer.email
  })
}
