# Vendored schemas for kubeconform

JSON schemas of the custom resources the chart renders, so `make helm-check` validates them too:

| File | Resource | Installed by |
|---|---|---|
| `external-secrets.io/externalsecret_v1.json` | `ExternalSecret` (external-secrets.io/v1) | External Secrets Operator |
| `external-secrets.io/secretstore_v1.json` | `SecretStore` (external-secrets.io/v1) | External Secrets Operator |
| `cloud.google.com/backendconfig_v1.json` | `BackendConfig` (cloud.google.com/v1) | GKE |
| `networking.gke.io/managedcertificate_v1.json` | `ManagedCertificate` (networking.gke.io/v1) | GKE |
| `networking.gke.io/frontendconfig_v1beta1.json` | `FrontendConfig` (networking.gke.io/v1beta1) | GKE |

Source: the datreeio CRDs catalog (`https://github.com/datreeio/CRDs-catalog`, branch `main`), fetched 2026-12-09.
The layout is kubeconform's `{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json`. Refresh them when the
operator's CRD version changes.
