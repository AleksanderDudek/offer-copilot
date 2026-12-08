#!/usr/bin/env bash
# Run a k6 scenario from its Docker image (nothing to install) against the load server:
#
#   export LOAD_API_KEY=$(openssl rand -hex 24)
#   uv run python scripts/e2e_server.py --load --latency 2      # in another terminal
#   loadtest/run.sh runs|graphql|sse [vus] [duration]
#
# The key reaches the container by name (`-e LOAD_API_KEY`), so it is never on a command line. The summary goes to
# loadtest/results/ (git-ignored). On macOS the container reaches the host as host.docker.internal; on Linux it
# shares the host's network. BASE_URL overrides either; RUN_BUDGET_MS sets the run-to-approval threshold.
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

docker run --rm -i ${network[@]+"${network[@]}"} --user "$(id -u):$(id -g)" \
  -e LOAD_API_KEY -e RUN_BUDGET_MS -e BASE_URL="$base" -e VUS="$vus" -e DURATION="$duration" \
  -v "$here:/scripts" -w /scripts \
  "grafana/k6:${K6_VERSION:-2.4.0}" run --summary-export "$summary" "$scenario.js"
echo "summary: loadtest/$summary"
