terraform {
  required_version = ">= 1.9"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }

  # State in a GCS bucket the operator creates first (docs/deploy.md):
  #   terraform init -backend-config="bucket=<state bucket>" -backend-config="prefix=offer-copilot"
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}
