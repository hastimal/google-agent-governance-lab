#!/usr/bin/env bash
# Metadata-auth smoke check for the governed workload identity.
#
# Creates a temporary Pod in the ambient namespace using service account K8S_SA and the SAME
# Agent Identity annotations as the governed Job, asks the GKE metadata server for an access
# token, and reports only PASS/FAIL. The token body is discarded inside the Pod (curl -o
# /dev/null); only the HTTP status code reaches the logs. Nothing is persisted. The Pod is
# always deleted (trap), even on failure or Ctrl-C.
#
# Exit: 0 PASS, 1 FAIL.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

TIMEOUT_S="${SMOKE_TIMEOUT_S:-180}"
require_tools gcloud kubectl envsubst
require_config
resolve_project_number
gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" >/dev/null 2>&1 || die "cannot get credentials for $CLUSTER_NAME"

mkdir -p "$BUILD_DIR"
manifest="$BUILD_DIR/metadata_smoke_pod.yaml"
render "$MANIFEST_DIR/metadata_smoke_pod.yaml" "$manifest"
probs="$(check_agent_identity_annotations "$manifest" pod)"
[ -z "$probs" ] || die "smoke Pod manifest is missing Agent Identity annotations: $probs"

cleanup() {
  kubectl delete pod "$SMOKE_POD_NAME" -n "$K8S_NAMESPACE" --ignore-not-found \
    --wait=false >/dev/null 2>&1 || true
  rm -f "$manifest"
}
trap cleanup EXIT

log "Metadata-auth smoke: $K8S_NAMESPACE/$SMOKE_POD_NAME (sa=$K8S_SA, $(expected_agent_identity))"
kubectl delete pod "$SMOKE_POD_NAME" -n "$K8S_NAMESPACE" --ignore-not-found --wait=true >/dev/null
kubectl apply -f "$manifest" >/dev/null

phase=""; deadline=$(( $(date +%s) + TIMEOUT_S ))
while [ "$(date +%s)" -lt "$deadline" ]; do
  phase="$(kubectl get pod "$SMOKE_POD_NAME" -n "$K8S_NAMESPACE" -o 'jsonpath={.status.phase}' 2>/dev/null || true)"
  case "$phase" in Succeeded|Failed) break;; esac
  sleep 3
done

# Only the HTTP status code is ever logged by the Pod; still, never echo raw logs.
code="$(kubectl logs "$SMOKE_POD_NAME" -n "$K8S_NAMESPACE" 2>/dev/null | tr -cd '0-9' | tail -c 3 || true)"
if [ "$phase" = Succeeded ] && [ "$code" = 200 ]; then
  ok "PASS: metadata server issued a token to the Agent Identity workload (HTTP 200; token not shown)"
  echo PASS
  exit 0
fi
warn "FAIL: metadata token request did not succeed (pod phase=${phase:-unknown}, http=${code:-none})"
echo "  Hints: connection reset (http=000) in an ambient namespace usually means the Pod lacks" >&2
echo "  Agent Identity / pod certificates; check annotations and that the cluster supports them." >&2
echo FAIL
exit 1
