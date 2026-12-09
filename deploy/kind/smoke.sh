#!/usr/bin/env bash
# Smoke test of a kind install (specs/014 AC9, AC5):
#   - /healthz answers; /health with the API key says ok, every MCP server ok, the knowledge base indexed;
#   - a pod without the API's labels cannot open a connection to an MCP server, while the API pod can.
# The API key is read from deploy/kind/.api-key and passed to curl through a header file, never echoed.
set -euo pipefail
: "${CONTEXT:?set CONTEXT}" "${NAMESPACE:?set NAMESPACE}"
FULLNAME=${FULLNAME:-offer-copilot}
IMAGE=${IMAGE:?set IMAGE (the app image loaded into kind)}
PORT=${SMOKE_PORT:-18000}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
k() { kubectl --context "$CONTEXT" -n "$NAMESPACE" "$@"; }

k port-forward "svc/$FULLNAME-api" "$PORT:8000" > /dev/null 2>&1 &
forward=$!
trap 'kill $forward 2> /dev/null || true' EXIT
for _ in $(seq 1 60); do
  if curl -fsS "http://127.0.0.1:$PORT/healthz" > /dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS "http://127.0.0.1:$PORT/healthz" > /dev/null
echo "ok: /healthz"

health=$(curl -fsS -H @<(printf 'X-API-Key: %s\n' "$(cat "$HERE/.api-key")") "http://127.0.0.1:$PORT/health")
printf '%s' "$health" | python3 -c '
import json, sys
h = json.load(sys.stdin)
mcp = {name: v.get("ok") for name, v in h["mcp"].items() if isinstance(v, dict)}
kb = h.get("knowledge_base", {})
print("health:", h["status"], "| database:", h["database"]["ok"], "| mcp:", mcp, "| chunks:", kb.get("chunks"),
      "| entities:", kb.get("entities"), "| models valid:", h["models"]["valid"])
problems = []
if not h["database"]["ok"]: problems.append("database")
if not mcp or not all(mcp.values()): problems.append("mcp")
if not kb.get("chunks"): problems.append("knowledge base is empty")
if h["status"] != "ok": problems.append("status " + h["status"])  # models without keys still count as valid
if problems: sys.exit("smoke: /health: " + ", ".join(problems))
'
echo "ok: /health"

# Network policy: the same connection from a pod that is not the API, then from the API.
probe='import socket, sys
try:
    socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=5).close()
    print("CONNECTED")
except OSError as exc:
    print("BLOCKED", type(exc).__name__)'
target="$FULLNAME-mcp-offers"
outsider=$(k run np-probe-$$ --image="$IMAGE" --image-pull-policy=Never --restart=Never --rm -i --quiet \
  --overrides='{"spec":{"automountServiceAccountToken":false,"securityContext":{"runAsNonRoot":true,"runAsUser":1000,"seccompProfile":{"type":"RuntimeDefault"}}}}' \
  --command -- python -c "$probe" "$target" 8101 2>&1 || true)
case "$outsider" in
  # dropped by the policy: the connection times out (a refused connection or a DNS failure proves nothing)
  *"BLOCKED TimeoutError"*) echo "ok: a pod without the API's labels cannot reach $target ($outsider)" ;;
  *) echo "smoke: network policy not enforced: a stray pod reached $target ($outsider)" >&2; exit 1 ;;
esac
inside=$(k exec "deploy/$FULLNAME-api" -c api -- python -c "$probe" "$target" 8101)
case "$inside" in
  *CONNECTED*) echo "ok: the API reaches $target" ;;
  *) echo "smoke: the API cannot reach $target ($inside)" >&2; exit 1 ;;
esac
echo "smoke test passed"
