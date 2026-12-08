#!/usr/bin/env bash
# Run a k6 scenario from its Docker image (nothing to install) against the load server:
#
#   export LOAD_API_KEY=$(openssl rand -hex 24)
#   uv run python scripts/e2e_server.py --load --latency 2      # in another terminal
#   loadtest/run.sh runs|graphql|sse [vus] [duration]
#
# The key reaches the container by name (`-e LOAD_API_KEY`), so it is never on a command line, and the run fails if
# it shows up in the summary, which goes to loadtest/results/ (git-ignored). On macOS the container reaches the host
# as host.docker.internal; on Linux it shares the host's network. BASE_URL overrides either; RUN_BUDGET_MS sets the
# run-to-approval threshold. The image is pinned by digest (multi-arch index of 2.4.0); K6_IMAGE overrides it.
set -euo pipefail

scenario=${1:?usage: loadtest/run.sh runs|graphql|sse [vus] [duration]}
vus=${2:-5}
duration=${3:-30s}
: "${LOAD_API_KEY:?export LOAD_API_KEY: the key the load server was started with}"
case "$scenario" in runs | graphql | sse) ;; *) echo "unknown scenario: $scenario" >&2; exit 2 ;; esac

here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$here/results"
if [ "$(uname)" = Darwin ]; then
  network=()
  base=${BASE_URL:-http://host.docker.internal:8766}
else
  network=(--network host)
  base=${BASE_URL:-http://127.0.0.1:8766}
fi
summary="results/$(date -u +%Y%m%dT%H%M%SZ)-$scenario-$vus.json"
image=${K6_IMAGE:-grafana/k6:2.4.0@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276}

status=0
docker run --rm -i ${network[@]+"${network[@]}"} --user "$(id -u):$(id -g)" \
  -e LOAD_API_KEY -e RUN_BUDGET_MS -e BASE_URL="$base" -e VUS="$vus" -e DURATION="$duration" \
  -v "$here:/scripts" -w /scripts \
  "$image" run --no-usage-report --summary-export "$summary" "$scenario.js" || status=$?
# the key is read from a process substitution (printf is a builtin), so it is not on grep's command line either
if [ -f "$here/$summary" ] && grep -qFf <(printf '%s\n' "$LOAD_API_KEY") "$here/$summary"; then
  rm -f "$here/$summary"
  echo "the API key showed up in the k6 summary: deleted it" >&2
  exit 1
fi
echo "summary: loadtest/$summary"
exit "$status"
