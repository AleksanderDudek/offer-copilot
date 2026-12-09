{{/* Names and labels ------------------------------------------------------------------------------------- */}}

{{- define "oc.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "oc.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else if contains (include "oc.name" .) .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "oc.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{/* Selector labels of one component: (dict "ctx" $ "component" "api") */}}
{{- define "oc.selectorLabels" -}}
app.kubernetes.io/name: {{ include "oc.name" .ctx }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{- define "oc.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .ctx.Chart.Name .ctx.Chart.Version | replace "+" "_" }}
{{ include "oc.selectorLabels" . }}
app.kubernetes.io/version: {{ .ctx.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .ctx.Release.Service }}
app.kubernetes.io/part-of: offer-copilot
{{- end -}}

{{- define "oc.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "oc.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- required "serviceAccount.name is required when serviceAccount.create is false" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* The other service accounts (specs/014 AC6): mcp-offers reads uploads; "internal" runs every pod that needs no
     cloud identity (profile-kb, tracker, Valkey, Postgres, the index and evals jobs); "secrets" is used by the
     SecretStore only, never by a pod. With serviceAccount.create=false they must exist under these names. */}}
{{- define "oc.serviceAccountName.offers" -}}
{{- printf "%s-mcp-offers" (include "oc.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* mcp-profile-kb's own account, with azure.search.enabled only (it then reads the Azure AI Search index). */}}
{{- define "oc.serviceAccountName.profileKb" -}}
{{- printf "%s-mcp-profile-kb" (include "oc.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* The service account of one MCP server: (dict "ctx" $ "name" "offers" "server" $s) */}}
{{- define "oc.mcpServiceAccountName" -}}
{{- if .server.uploads -}}
{{- include "oc.serviceAccountName.offers" .ctx -}}
{{- else if and (eq .name "profile-kb") .ctx.Values.azure.search.enabled -}}
{{- include "oc.serviceAccountName.profileKb" .ctx -}}
{{- else -}}
{{- include "oc.serviceAccountName.internal" .ctx -}}
{{- end -}}
{{- end -}}

{{/* "true" when a component's pods call Azure with Microsoft Entra ID through Workload Identity: (dict "ctx" $
     "component" "api"). Only these pods get the label, so the webhook projects a token into no other pod. */}}
{{- define "oc.azureIdentity" -}}
{{- $az := .ctx.Values.azure -}}
{{- if $az.workloadIdentity.enabled -}}
{{- if eq .component "api" -}}true
{{- else if and (eq .component "mcp-offers") (or $az.blob.enabled $az.documentIntelligence.enabled) -}}true
{{- else if and (eq .component "mcp-profile-kb") $az.search.enabled -}}true
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Pod template labels: the component's labels, plus the Workload Identity label where it applies. */}}
{{- define "oc.podLabels" -}}
{{ include "oc.labels" . }}
{{- if include "oc.azureIdentity" . }}
azure.workload.identity/use: "true"
{{- end }}
{{- end -}}

{{- define "oc.serviceAccountName.internal" -}}
{{- printf "%s-internal" (include "oc.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "oc.serviceAccountName.secrets" -}}
{{- printf "%s-secrets" (include "oc.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Service name of one MCP server: (dict "ctx" $ "name" "offers") */}}
{{- define "oc.mcpName" -}}
{{- printf "%s-mcp-%s" (include "oc.fullname" .ctx) .name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "oc.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) -}}
{{- end -}}

{{/* Security: one definition for every pod and container (specs/014 AC2) -------------------------------- */}}

{{/* Pod security context with the image's non-root user: (dict "uid" 1000 "gid" 1000) */}}
{{- define "oc.podSecurity" -}}
runAsNonRoot: true
runAsUser: {{ .uid }}
runAsGroup: {{ .gid }}
fsGroup: {{ .gid }}
fsGroupChangePolicy: OnRootMismatch
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "oc.containerSecurity" -}}
readOnlyRootFilesystem: true
allowPrivilegeEscalation: false
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/* Environment ---------------------------------------------------------------------------------------- */}}

{{/* Secret keys as env: (dict "ctx" $ "keys" (list "DATABASE_URL") "optional" (list "ANTHROPIC_API_KEY")) */}}
{{- define "oc.secretEnv" -}}
{{- $secret := .ctx.Values.secrets.existingSecret -}}
{{- range .keys }}
- name: {{ . }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret }}
      key: {{ . }}
{{- end }}
{{- range (default (list) .optional) }}
- name: {{ . }}
  valueFrom:
    secretKeyRef:
      name: {{ $secret }}
      key: {{ . }}
      optional: true
{{- end }}
{{- end -}}

{{/* Settings every app container shares; the database helper migrates only in the API's init container.
     Called with (dict "ctx" $ "component" <api | mcp-<name> | evals>). */}}
{{- define "oc.appEnv" -}}
{{- $v := .ctx.Values -}}
- name: APPLY_MIGRATIONS
  value: "false"
- name: LOG_JSON
  value: "true"
{{- with $v.modelProfile }}
- name: MODEL_PROFILE
  value: {{ . | quote }}
{{- end }}
{{- with $v.embeddings.model }}
- name: EMBEDDINGS_MODEL
  value: {{ . | quote }}
{{- end }}
- name: HF_HOME
  value: /models/hf
{{- if $v.embeddings.preloaded }}
- name: FASTEMBED_CACHE_DIR
  value: /opt/models
- name: HF_HUB_OFFLINE
  value: "1"
{{- end }}
{{- include "oc.dbTlsEnv" .ctx }}
{{- include "oc.azureEnv" . }}
{{- range $name, $value := $v.env }}
- name: {{ $name }}
  value: {{ $value | toString | quote }}
{{- end }}
{{- end -}}

{{/* The settings the azure.* switches imply (specs/015), so they cannot disagree.
     - AZURE_TOKEN_CREDENTIALS pins DefaultAzureCredential to one credential: the workload identity in the pods
       that have one, the environment (nothing, unless someone sets a secret) in the others. No pod falls back to
       the node's managed identity through the instance metadata service.
     - The evals job runs its own database with the MCP servers inside the pod: it keeps the local backends, so it
       never syncs into, reads or deletes from the deployment's index, container or document service. */}}
{{- define "oc.azureEnv" -}}
{{- $az := .ctx.Values.azure -}}
{{- $evals := eq .component "evals" -}}
{{- if $az.workloadIdentity.enabled }}
- name: AZURE_TOKEN_CREDENTIALS
  value: {{ ternary "WorkloadIdentityCredential" "EnvironmentCredential" (eq (include "oc.azureIdentity" .) "true") }}
{{- end }}
{{- if and (eq .ctx.Values.modelProfile "azure") (not $az.models.endpoint) }}
{{- fail "azure.models.endpoint is required with modelProfile: azure (without it the OpenAI client would call api.openai.com)" }}
{{- end }}
{{- with $az.models.endpoint }}
- name: AZURE_AI_ENDPOINT
  value: {{ . | quote }}
- name: MODEL_PROVIDERS
  value: azure
{{- end }}
{{- if $evals }}
{{- if or $az.blob.enabled $az.search.enabled $az.documentIntelligence.enabled }}
- name: BLOB_STORE
  value: local
- name: RETRIEVAL_BACKEND
  value: pg
- name: DOCUMENT_PARSERS
  value: builtin
{{- end }}
{{- else }}
{{- if $az.blob.enabled }}
- name: BLOB_STORE
  value: azure
- name: AZURE_STORAGE_ACCOUNT_URL
  value: {{ required "azure.blob.accountUrl is required with azure.blob.enabled" $az.blob.accountUrl | quote }}
- name: AZURE_STORAGE_CONTAINER
  value: {{ required "azure.blob.container is required with azure.blob.enabled" $az.blob.container | quote }}
{{- end }}
{{- if $az.search.enabled }}
- name: RETRIEVAL_BACKEND
  value: azure_ai_search
- name: AZURE_SEARCH_ENDPOINT
  value: {{ required "azure.search.endpoint is required with azure.search.enabled" $az.search.endpoint | quote }}
- name: AZURE_SEARCH_INDEX
  value: {{ required "azure.search.index is required with azure.search.enabled (one index per environment; the app deletes documents its database does not have)" $az.search.index | quote }}
{{- end }}
{{- if $az.documentIntelligence.enabled }}
- name: DOCUMENT_PARSERS
  value: builtin,azure_document_intelligence
- name: AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT
  value: {{ required "azure.documentIntelligence.endpoint is required with azure.documentIntelligence.enabled" $az.documentIntelligence.endpoint | quote }}
{{- end }}
{{- end }}
{{- end -}}

{{/* With database.serverCaCert, libpq checks the database server's certificate against it (PGSSLMODE and
     PGSSLROOTCERT apply to every connection whose URL sets no sslmode). */}}
{{- define "oc.dbTlsEnv" -}}
{{- if .Values.database.serverCaCert }}
- name: PGSSLMODE
  value: verify-ca
- name: PGSSLROOTCERT
  value: /etc/db-ca/ca.pem
{{- end }}
{{- end -}}

{{/* Volumes -------------------------------------------------------------------------------------------- */}}

{{/* Writable scratch space every app pod has: /tmp and the model cache (an emptyDir unless the image has the model). */}}
{{- define "oc.scratchVolumes" -}}
- name: tmp
  emptyDir:
    sizeLimit: {{ .Values.scratch.tmpSize }}
- name: models
  emptyDir:
    sizeLimit: {{ if .Values.embeddings.preloaded }}64Mi{{ else }}{{ .Values.scratch.modelsSize }}{{ end }}
{{- end -}}

{{- define "oc.scratchMounts" -}}
- name: tmp
  mountPath: /tmp
- name: models
  mountPath: /models
{{- end -}}

{{/* The repository's config/*.yaml, one file per mount so nothing else in /app/config is hidden. */}}
{{- define "oc.configVolume" -}}
- name: config
  configMap:
    name: {{ include "oc.fullname" . }}-config
{{- if .Values.database.serverCaCert }}
- name: db-ca
  configMap:
    name: {{ include "oc.fullname" . }}-db-ca
{{- end }}
{{- end -}}

{{- define "oc.dbCaMount" -}}
{{- if .Values.database.serverCaCert }}
- name: db-ca
  mountPath: /etc/db-ca
  readOnly: true
{{- end }}
{{- end -}}

{{- define "oc.configMounts" -}}
{{- range $path, $_ := .Files.Glob "files/config/*.yaml" }}
- name: config
  mountPath: /app/config/{{ base $path }}
  subPath: {{ base $path }}
  readOnly: true
{{- end }}
{{- include "oc.dbCaMount" . }}
{{- end -}}

{{/* Profile documents and offer uploads: one PVC (kind) or one GCS bucket through GCS FUSE (GKE).
     (dict "ctx" $ "readOnly" true "only" (list "uploads")) */}}
{{- define "oc.dataVolumes" -}}
{{- $p := .ctx.Values.persistence -}}
{{- $ro := default false .readOnly -}}
{{- if eq $p.mode "gcsfuse" }}
{{- range (default (list "profile" "uploads") .only) }}
- name: data-{{ . }}
  csi:
    driver: gcsfuse.csi.storage.gke.io
    readOnly: {{ $ro }}
    volumeAttributes:
      bucketName: {{ required (printf "persistence.gcsfuse.buckets.%s is required with persistence.mode=gcsfuse" .) (get $p.gcsfuse.buckets .) }}
      mountOptions: "implicit-dirs,uid=1000,gid=1000,file-mode=0640,dir-mode=0750"
{{- end }}
{{- else if eq $p.mode "pvc" }}
- name: data
  persistentVolumeClaim:
    claimName: {{ default (printf "%s-data" (include "oc.fullname" .ctx)) $p.pvc.existingClaim }}
    readOnly: {{ $ro }}
{{- else }}
{{- fail (printf "persistence.mode must be pvc or gcsfuse, not %q" $p.mode) }}
{{- end }}
{{- end -}}

{{- define "oc.dataMounts" -}}
{{- $ro := default false .readOnly -}}
{{- range (default (list "profile" "uploads") .only) }}
- name: {{ if eq $.ctx.Values.persistence.mode "gcsfuse" }}data-{{ . }}{{ else }}data{{ end }}
  mountPath: /app/data/{{ . }}
  {{- if ne $.ctx.Values.persistence.mode "gcsfuse" }}
  subPath: {{ . }}
  {{- end }}
  readOnly: {{ $ro }}
{{- end }}
{{- end -}}

{{/* Pod annotations: the config checksum rolls pods on a config change; GCS FUSE needs its sidecar where the
     pod mounts the files. (dict "ctx" $ "data" true) */}}
{{- define "oc.podAnnotations" -}}
checksum/config: {{ include (print .ctx.Template.BasePath "/configmap.yaml") .ctx | sha256sum }}
{{- if and .data (eq .ctx.Values.persistence.mode "gcsfuse") }}
gke-gcsfuse/volumes: "true"
{{- end }}
{{- end -}}
