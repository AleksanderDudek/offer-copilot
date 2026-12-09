#!/usr/bin/env bash
# The Secret the Helm chart reads, for a kind cluster (specs/014 AC9).
#
# Generated values live in git-ignored files next to this script (mode 600), so a second `make k8s-up` reuses
# them: .api-key (send it as `X-API-Key`), .admin-token (admin endpoints), .mcp-token, .postgres-password and
# .evals-password (the evals job's own database user, which cannot reach the app's database).
# Provider keys (ANTHROPIC_API_KEY, OPENAI_API_KEY, GOOGLE_API_KEY) are copied from ./.env when it has them.
# No value is printed or put on a command line: kubectl reads an env file from a process substitution, and the
# Secret is applied server-side (no last-applied annotation holding a copy of the data).
set -euo pipefail
: "${CONTEXT:?set CONTEXT (kubectl context)}" "${NAMESPACE:?set NAMESPACE}"
FULLNAME=${FULLNAME:-offer-copilot}
SECRET=${SECRET:-offer-copilot}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
umask 077

keep() {  # keep NAME: the value stored in NAME next to this script, generated the first time
  local file="$HERE/$1"
  if [ ! -s "$file" ]; then
    python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$file"
  fi
  cat "$file"
}

provider_key() {  # provider_key NAME: NAME's value in ./.env (read, never sourced), or nothing
  local line=""
  if [ -f "$ROOT/.env" ]; then
    line=$(grep -E "^(export[[:space:]]+)?$1=" "$ROOT/.env" | tail -n 1 || true)
  fi
  line=${line#*=}
  line=${line%$'\r'}
  line=${line%\"}; line=${line#\"}; line=${line%\'}; line=${line#\'}
  printf '%s' "$line"
}

env_file() {
  local pg evals value key
  pg=$(keep .postgres-password)
  evals=$(keep .evals-password)
  printf 'POSTGRES_PASSWORD=%s\n' "$pg"
  printf 'POSTGRES_EVALS_PASSWORD=%s\n' "$evals"
  printf 'DATABASE_URL=postgresql://copilot:%s@%s-postgres:5432/copilot\n' "$pg" "$FULLNAME"
  printf 'EVAL_DATABASE_URL=postgresql://copilot_evals:%s@%s-postgres:5432/copilot_evals\n' "$evals" "$FULLNAME"
  printf 'MCP_AUTH_TOKEN=%s\n' "$(keep .mcp-token)"
  printf 'API_KEYS=kind:%s\n' "$(keep .api-key)"
  printf 'ADMIN_TOKEN=%s\n' "$(keep .admin-token)"
  for key in ANTHROPIC_API_KEY OPENAI_API_KEY GOOGLE_API_KEY; do
    value=$(provider_key "$key")
    if [ -n "$value" ]; then
      printf '%s=%s\n' "$key" "$value"
    fi
  done
}

kubectl --context "$CONTEXT" -n "$NAMESPACE" create secret generic "$SECRET" \
    --from-env-file=<(env_file) --dry-run=client -o yaml \
  | kubectl --context "$CONTEXT" -n "$NAMESPACE" apply --server-side --force-conflicts \
    --field-manager=offer-copilot-kind -f - > /dev/null
echo "secret/$SECRET is in namespace $NAMESPACE (values in deploy/kind/.*, git-ignored)"
