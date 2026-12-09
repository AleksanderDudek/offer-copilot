# specs/014 AC10: the module's shape, checked offline against a mock Google provider (nothing is created).

# The mock's generated strings would fail the provider's own validators, so ids it checks get realistic values.
mock_provider "google" {
  mock_resource "google_compute_network" {
    defaults = { id = "projects/test-project/global/networks/offer-copilot" }
  }
  mock_resource "google_compute_subnetwork" {
    defaults = { id = "projects/test-project/regions/europe-west1/subnetworks/offer-copilot" }
  }
  mock_resource "google_secret_manager_secret" {
    defaults = { id = "projects/test-project/secrets/offer-copilot-mock" }
  }
  mock_resource "google_iam_workload_identity_pool" {
    defaults = { name = "projects/123456/locations/global/workloadIdentityPools/offer-copilot-github" }
  }
  mock_resource "google_sql_database_instance" {
    defaults = { server_ca_cert = [{ cert = "-----BEGIN CERTIFICATE-----\nMOCK\n-----END CERTIFICATE-----\n" }] }
  }
  mock_resource "google_compute_global_address" {
    defaults = { address = "10.20.0.0" }
  }
}

override_resource {
  target = google_service_account.api
  values = {
    email  = "offer-copilot-api@test-project.iam.gserviceaccount.com"
    member = "serviceAccount:offer-copilot-api@test-project.iam.gserviceaccount.com"
    name   = "projects/test-project/serviceAccounts/offer-copilot-api@test-project.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.offers
  values = {
    email  = "offer-copilot-offers@test-project.iam.gserviceaccount.com"
    member = "serviceAccount:offer-copilot-offers@test-project.iam.gserviceaccount.com"
    name   = "projects/test-project/serviceAccounts/offer-copilot-offers@test-project.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.secrets
  values = {
    email  = "offer-copilot-secrets@test-project.iam.gserviceaccount.com"
    member = "serviceAccount:offer-copilot-secrets@test-project.iam.gserviceaccount.com"
    name   = "projects/test-project/serviceAccounts/offer-copilot-secrets@test-project.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.nodes
  values = {
    email  = "offer-copilot-nodes@test-project.iam.gserviceaccount.com"
    member = "serviceAccount:offer-copilot-nodes@test-project.iam.gserviceaccount.com"
    name   = "projects/test-project/serviceAccounts/offer-copilot-nodes@test-project.iam.gserviceaccount.com"
  }
}

override_resource {
  target = google_service_account.deployer
  values = {
    email  = "offer-copilot-deployer@test-project.iam.gserviceaccount.com"
    member = "serviceAccount:offer-copilot-deployer@test-project.iam.gserviceaccount.com"
    name   = "projects/test-project/serviceAccounts/offer-copilot-deployer@test-project.iam.gserviceaccount.com"
  }
}

variables {
  project_id           = "test-project"
  host                 = "copilot.example.com"
  github_repository    = "octo-org/offer-copilot"
  github_repository_id = "123456789"
}

run "cluster" {
  command = apply

  assert {
    condition     = google_container_cluster.main.enable_autopilot
    error_message = "the cluster is Autopilot"
  }
  assert {
    condition     = google_container_cluster.main.private_cluster_config[0].enable_private_nodes
    error_message = "nodes have private addresses only"
  }
  assert {
    condition     = google_container_cluster.main.release_channel[0].channel == "REGULAR"
    error_message = "the cluster follows a release channel"
  }
  assert {
    condition     = google_container_cluster.main.control_plane_endpoints_config[0].dns_endpoint_config[0].allow_external_traffic
    error_message = "the pipeline reaches the control plane through the DNS endpoint"
  }
  assert {
    condition     = !google_container_cluster.main.control_plane_endpoints_config[0].ip_endpoints_config[0].enabled
    error_message = "no IP endpoint"
  }
  assert {
    condition     = google_container_cluster.main.deletion_protection
    error_message = "the cluster is protected from destroy"
  }
  assert {
    condition     = google_container_cluster.main.cluster_autoscaling[0].auto_provisioning_defaults[0].service_account == google_service_account.nodes.email
    error_message = "nodes run as their own service account, not the Compute Engine default"
  }
  assert {
    condition = (
      google_project_iam_member.nodes.role == "roles/container.defaultNodeServiceAccount" &&
      google_artifact_registry_repository_iam_member.nodes.role == "roles/artifactregistry.reader"
    )
    error_message = "the node account writes logs and metrics and reads images, nothing else"
  }
}

run "database" {
  command = apply

  assert {
    condition     = google_sql_database_instance.main.database_version == "POSTGRES_16"
    error_message = "Postgres 16"
  }
  assert {
    condition     = !google_sql_database_instance.main.settings[0].ip_configuration[0].ipv4_enabled
    error_message = "no public IP"
  }
  assert {
    condition     = google_sql_database_instance.main.settings[0].ip_configuration[0].private_network == google_compute_network.main.id
    error_message = "a private IP in the cluster's network"
  }
  assert {
    condition     = google_sql_database_instance.main.settings[0].ip_configuration[0].ssl_mode == "ENCRYPTED_ONLY"
    error_message = "SSL required"
  }
  assert {
    condition     = google_sql_database_instance.main.settings[0].ip_configuration[0].server_ca_mode == "GOOGLE_MANAGED_INTERNAL_CA"
    error_message = "a CA of this instance alone, so verify-ca accepts no other instance's certificate"
  }
  assert {
    condition     = google_sql_database_instance.main.deletion_protection && google_sql_database_instance.main.settings[0].deletion_protection_enabled
    error_message = "deletion protection, in Terraform and in the API"
  }
  assert {
    condition = (
      google_sql_database_instance.main.settings[0].backup_configuration[0].enabled &&
      google_sql_database_instance.main.settings[0].backup_configuration[0].point_in_time_recovery_enabled
    )
    error_message = "backups with point-in-time recovery"
  }
  assert {
    condition     = google_sql_database.app.name == "copilot" && google_sql_database.evals.name == "copilot_evals"
    error_message = "the app's database and the evaluations' own"
  }
}

run "secrets_registry_bucket" {
  command = apply

  assert {
    condition     = sort(keys(google_secret_manager_secret.app)) == sort(var.secret_keys)
    error_message = "one secret per key"
  }
  assert {
    condition     = alltrue([for k, s in google_secret_manager_secret.app : s.secret_id == "offer-copilot-${k}"])
    error_message = "secret ids are <name>-<KEY>, as the chart's externalSecrets.prefix expects"
  }
  assert {
    condition     = google_artifact_registry_repository.app.format == "DOCKER" && google_artifact_registry_repository.app.docker_config[0].immutable_tags
    error_message = "a Docker repository with immutable tags"
  }
  assert {
    condition = alltrue([
      for b in google_storage_bucket.files : b.uniform_bucket_level_access && b.public_access_prevention == "enforced"
    ]) && sort(keys(google_storage_bucket.files)) == tolist(["profile", "uploads"])
    error_message = "two buckets, profile and uploads, with uniform access and public access prevention"
  }
  assert {
    condition     = sort(keys(google_project_iam_audit_config.data_access)) == tolist(["secretmanager.googleapis.com", "storage.googleapis.com"])
    error_message = "Data Access audit logs for the files and the secrets"
  }

  assert {
    condition     = alltrue([for c in google_project_iam_audit_config.data_access : toset([for l in c.audit_log_config : l.log_type]) == toset(["ADMIN_READ", "DATA_READ", "DATA_WRITE"])])
    error_message = "every read and write of the files and the secrets is logged"
  }
}

run "workload_identity" {
  command = apply

  assert {
    condition = (
      google_service_account_iam_member.workload_identity["api"].member == "serviceAccount:test-project.svc.id.goog[copilot/offer-copilot]" &&
      google_service_account_iam_member.workload_identity["offers"].member == "serviceAccount:test-project.svc.id.goog[copilot/offer-copilot-mcp-offers]" &&
      google_service_account_iam_member.workload_identity["secrets"].member == "serviceAccount:test-project.svc.id.goog[copilot/offer-copilot-secrets]"
    )
    error_message = "each Google identity is acted as by the chart's matching service account only"
  }
  assert {
    condition = alltrue([
      for m in google_secret_manager_secret_iam_member.secrets :
      m.role == "roles/secretmanager.secretAccessor" && m.member == google_service_account.secrets.member
    ]) && length(google_secret_manager_secret_iam_member.secrets) == length(var.secret_keys)
    error_message = "only the secrets identity (the SecretStore's) reads the secrets, one grant per secret"
  }
  assert {
    condition = alltrue([
      for k, m in google_storage_bucket_iam_member.api :
      m.role == "roles/storage.objectUser" && m.bucket == google_storage_bucket.files[k].name
    ]) && length(google_storage_bucket_iam_member.api) == 2
    error_message = "the API reads and writes both file buckets"
  }
  assert {
    condition = (
      google_storage_bucket_iam_member.offers.role == "roles/storage.objectViewer" &&
      google_storage_bucket_iam_member.offers.bucket == google_storage_bucket.files["uploads"].name
    )
    error_message = "mcp-offers reads uploads only, never the profile"
  }
}

run "renamed_release" {
  command = apply

  variables {
    name      = "copilot-stg"
    namespace = "stg"
  }

  assert {
    condition     = google_service_account_iam_member.workload_identity["secrets"].member == "serviceAccount:test-project.svc.id.goog[stg/copilot-stg-secrets]"
    error_message = "the bindings follow the name and namespace"
  }
  assert {
    condition     = yamldecode(output.helm_values).fullnameOverride == "copilot-stg"
    error_message = "the chart's names (its service accounts) follow the name, whatever the release is called"
  }
  assert {
    condition     = output.github_variables.HELM_RELEASE == "copilot-stg" && output.github_variables.K8S_NAMESPACE == "stg"
    error_message = "the pipeline deploys the release and namespace the bindings name"
  }
  assert {
    condition     = strcontains(output.deployer_rbac, "namespace: stg") && output.secret_prefix == "copilot-stg-"
    error_message = "the deployer's Role is in the release's namespace"
  }
}

run "github_federation" {
  command = apply

  assert {
    condition     = google_iam_workload_identity_pool_provider.github.oidc[0].issuer_uri == "https://token.actions.githubusercontent.com"
    error_message = "GitHub's OIDC issuer"
  }
  assert {
    condition = alltrue([
      for part in [
        "assertion.repository == 'octo-org/offer-copilot'",
        "assertion.repository_id == '123456789'",
        "assertion.ref == 'refs/heads/main'",
        "assertion.environment == 'staging'",
        "assertion.job_workflow_ref == 'octo-org/offer-copilot/.github/workflows/deploy.yml@refs/heads/main'",
        "assertion.event_name == 'push'",
      ] : strcontains(google_iam_workload_identity_pool_provider.github.attribute_condition, part)
    ])
    error_message = "tokens only from this repository's deploy workflow, on a push to main, in the staging environment"
  }
  assert {
    condition     = endswith(google_service_account_iam_member.deployer_federation.member, "/attribute.repository_id/123456789")
    error_message = "the repository (by id) may act as the deployer"
  }
  assert {
    condition = (
      google_artifact_registry_repository_iam_member.deployer.role == "roles/artifactregistry.writer" &&
      google_project_iam_member.deployer.role == google_project_iam_custom_role.deployer.id &&
      sort(google_project_iam_custom_role.deployer.permissions) == tolist(["container.clusters.connect", "container.clusters.get"])
    )
    error_message = "the deployer pushes images and reaches the control plane; IAM grants it nothing inside the cluster"
  }
  assert {
    condition = (
      yamldecode(split("\n---\n", output.deployer_rbac)[1]).subjects[0].name == google_service_account.deployer.email &&
      yamldecode(split("\n---\n", output.deployer_rbac)[0]).metadata.namespace == "copilot" &&
      !anytrue([for r in yamldecode(split("\n---\n", output.deployer_rbac)[0]).rules : contains(r.resources, "secrets")]) &&
      !anytrue([for r in yamldecode(split("\n---\n", output.deployer_rbac)[0]).rules : contains(r.resources, "pods/exec")])
    )
    error_message = "in the cluster, the deployer gets a Role in the release's namespace, without Secrets"
  }
  assert {
    condition = (
      !anytrue([for r in yamldecode(split("\n---\n", output.deployer_rbac)[0]).rules : contains(r.resources, "persistentvolumeclaims") || contains(r.resources, "statefulsets")]) &&
      yamldecode(split("\n---\n", output.deployer_rbac)[2]).kind == "ValidatingAdmissionPolicy" &&
      strcontains(yamldecode(split("\n---\n", output.deployer_rbac)[2]).spec.validations[0].expression, "'offer-copilot-secrets'") &&
      yamldecode(split("\n---\n", output.deployer_rbac)[2]).spec.matchConstraints.namespaceSelector.matchLabels["kubernetes.io/metadata.name"] == "copilot" &&
      yamldecode(split("\n---\n", output.deployer_rbac)[3]).spec.validationActions == ["Deny"]
    )
    error_message = "no data-holding kinds for the deployer; no pod may run as the secrets identity"
  }
}

run "helm_values" {
  command = apply

  assert {
    condition     = yamldecode(output.helm_values).externalSecrets.prefix == "offer-copilot-"
    error_message = "the chart reads the secrets this module creates"
  }
  assert {
    condition     = !contains(yamldecode(output.helm_values).externalSecrets.keys, "EVAL_DATABASE_URL")
    error_message = "EVAL_DATABASE_URL is added by the chart only when evals are enabled"
  }
  assert {
    condition     = yamldecode(output.helm_values).ingress.host == "copilot.example.com"
    error_message = "the host goes to the managed certificate"
  }
  assert {
    condition     = startswith(yamldecode(output.helm_values).api.forwardedAllowIps, "130.211.0.0/22,35.191.0.0/16,")
    error_message = "uvicorn trusts the load balancer's ranges and address only"
  }
  assert {
    condition     = output.github_variables.IMAGE_REPOSITORY == yamldecode(output.helm_values).image.repository
    error_message = "the pipeline pushes to the repository the chart pulls from"
  }
  assert {
    condition     = output.github_variables.GCP_DEPLOYER_SERVICE_ACCOUNT == google_service_account.deployer.email
    error_message = "the pipeline impersonates the deployer"
  }
  assert {
    condition = (
      yamldecode(output.helm_values).serviceAccount.annotations["iam.gke.io/gcp-service-account"] == google_service_account.api.email &&
      yamldecode(output.helm_values).serviceAccount.offers.annotations["iam.gke.io/gcp-service-account"] == google_service_account.offers.email &&
      yamldecode(output.helm_values).externalSecrets.serviceAccount.annotations["iam.gke.io/gcp-service-account"] == google_service_account.secrets.email
    )
    error_message = "each chart service account is linked to its own Google identity"
  }
  assert {
    condition     = yamldecode(output.helm_values).networkPolicy.egress.databaseCidr == "10.20.0.0/20"
    error_message = "the MCP servers' egress reaches the database's private range"
  }
  assert {
    condition     = startswith(yamldecode(output.helm_values).database.serverCaCert, "-----BEGIN CERTIFICATE-----")
    error_message = "connections check the database server's certificate"
  }
  assert {
    condition = (
      yamldecode(output.helm_values).ingress.gke.securityPolicy == google_compute_security_policy.edge.name &&
      yamldecode(output.helm_values).ingress.gke.sslPolicy == google_compute_ssl_policy.edge.name &&
      google_compute_ssl_policy.edge.min_tls_version == "TLS_1_2"
    )
    error_message = "the load balancer gets the Cloud Armor policy and TLS 1.2 or later"
  }
  assert {
    condition = anytrue([
      for r in google_compute_security_policy.edge.rule :
      r.action == "deny(403)" && strcontains(r.match[0].expr[0].expression, "startsWith('/admin')")
      if length(r.match[0].expr) > 0
    ])
    error_message = "the admin endpoints are not reachable through the load balancer"
  }
}

run "refuses_a_malformed_repository" {
  command = plan

  variables {
    github_repository = "not a repository"
  }

  expect_failures = [var.github_repository]
}
