variable "project_id" {
  description = "GCP project that holds everything this module creates."
  type        = string
}

variable "region" {
  description = "Region of the cluster, the database, the bucket and the image repository."
  type        = string
  default     = "europe-west1"
}

variable "name" {
  description = "Name prefix of the resources and the chart's fullnameOverride (helm_values): its service accounts are <name>, <name>-mcp-offers and <name>-secrets."
  type        = string
  default     = "offer-copilot"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.name))
    error_message = "name: 3-21 lower-case letters, digits or hyphens, starting with a letter."
  }
}

variable "namespace" {
  description = "Kubernetes namespace the chart is installed in."
  type        = string
  default     = "copilot"
}

variable "host" {
  description = "Public host name of the app (DNS A record to the ingress address; the managed certificate's domain)."
  type        = string
}

variable "github_repository" {
  description = "owner/name of the GitHub repository whose deploy workflow may deploy (Workload Identity Federation)."
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$", var.github_repository))
    error_message = "github_repository: owner/name."
  }
}

variable "github_repository_id" {
  description = "Numeric id of that repository: also required in tokens, so a re-created repository of the same name is not trusted."
  type        = string

  validation {
    condition     = can(regex("^[0-9]+$", var.github_repository_id))
    error_message = "github_repository_id: digits (gh api repos/OWNER/NAME --jq .id)."
  }
}

variable "github_environment" {
  description = "GitHub environment of the deploy job; tokens from other environments are refused."
  type        = string
  default     = "staging"
}

variable "secret_keys" {
  description = "Secret Manager secrets to create (no values): the chart's externalSecrets.keys plus EVAL_DATABASE_URL."
  type        = list(string)
  default     = ["DATABASE_URL", "MCP_AUTH_TOKEN", "API_KEYS", "ADMIN_TOKEN", "ANTHROPIC_API_KEY", "EVAL_DATABASE_URL"]
}

variable "db_tier" {
  description = "Cloud SQL machine tier."
  type        = string
  default     = "db-custom-1-3840"
}

variable "db_high_availability" {
  description = "Regional (failover) Cloud SQL instance instead of zonal."
  type        = bool
  default     = false
}

variable "deletion_protection" {
  description = "Protect the cluster and the database from terraform destroy."
  type        = bool
  default     = true
}

variable "subnet_cidr" {
  description = "Primary range of the cluster's subnet."
  type        = string
  default     = "10.10.0.0/20"
}

variable "pods_cidr" {
  description = "Secondary range for pods."
  type        = string
  default     = "10.20.0.0/16"
}

variable "services_cidr" {
  description = "Secondary range for services."
  type        = string
  default     = "10.30.0.0/20"
}

variable "edge_requests_per_minute" {
  description = "Requests a minute one address may send through the load balancer before Cloud Armor bans it for 10 minutes."
  type        = number
  default     = 600
}
