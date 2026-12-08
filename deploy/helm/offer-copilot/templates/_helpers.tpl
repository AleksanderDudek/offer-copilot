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

{{/* Settings every app container shares; the database helper migrates only in the API's init container. */}}
{{- define "oc.appEnv" -}}
- name: APPLY_MIGRATIONS
  value: "false"
- name: LOG_JSON
  value: "true"
{{- with .Values.modelProfile }}
- name: MODEL_PROFILE
  value: {{ . | quote }}
{{- end }}
{{- with .Values.embeddings.model }}
- name: EMBEDDINGS_MODEL
  value: {{ . | quote }}
{{- end }}
- name: HF_HOME
  value: /models/hf
{{- if .Values.embeddings.preloaded }}
- name: FASTEMBED_CACHE_DIR
  value: /opt/models
- name: HF_HUB_OFFLINE
  value: "1"
{{- end }}
{{- range $name, $value := .Values.env }}
- name: {{ $name }}
  value: {{ $value | toString | quote }}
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
{{- end -}}

{{- define "oc.configMounts" -}}
{{- range $path, $_ := .Files.Glob "files/config/*.yaml" }}
- name: config
  mountPath: /app/config/{{ base $path }}
  subPath: {{ base $path }}
  readOnly: true
{{- end }}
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
      bucketName: {{ required "persistence.gcsfuse.bucket is required with persistence.mode=gcsfuse" $p.gcsfuse.bucket }}
      mountOptions: {{ printf "implicit-dirs,only-dir=%s,uid=1000,gid=1000,file-mode=0640,dir-mode=0750" . | quote }}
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
