#!/usr/bin/env bash
# Metadata-auth smoke check for the governed workload identity (Deployment-based).
#
# Creates a temporary Deployment in the ambient namespace using service account K8S_SA and the
# SAME Agent Identity annotations as the runner, waits until Ready, then checks:
#   1. the injected `gke-workload-spiffe-credentials` volume exists on the Pod
#   2. a metadata-server token request returns HTTP 200
# The token request runs via `kubectl exec curl -o /dev/null -w %{http_code}`: the token body
# is discarded inside the Pod and only the 3-digit status code is returned. Nothing is logged
# or persisted. The Deployment is always deleted (trap), even on failure or Ctrl-C.
#
# Exit: 0 PASS, 1 FAIL.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

READY_TIMEOUT="${SMOKE_READY_TIMEOUT:-180s}"
TOKEN_URL="http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token"
require_tools gcloud kubectl envsubst
require_config
resolve_project_number
gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" >/dev/null 2>&1 || die "cannot get credentials for $CLUSTER_NAME"

mkdir -p "$BUILD_DIR"
manifest="$BUILD_DIR/metadata_smoke_deployment.yaml"
render "$MANIFEST_DIR/metadata_smoke_deployment.yaml" "$manifest"
probs="$(check_agent_identity_annotations "$manifest" pod_template)"
[ -z "$probs" ] || die "smoke Deployment is missing Agent Identity annotations: $probs"

cleanup() {
  kubectl delete deployment "$SMOKE_DEPLOYMENT_NAME" -n "$K8S_NAMESPACE" --ignore-not-found \
    --wait=false >/dev/null 2>&1 || true
  rm -f "$manifest"
}
trap cleanup EXIT

fail_smoke() {
  warn "FAIL: $1"
  echo "  Hints: http=000 / connection reset in an ambient namespace usually means Agent Identity" >&2
  echo "  or pod certificates were not applied (check the $SPIFFE_VOLUME volume)." >&2
  echo FAIL
  exit 1
}

log "Metadata-auth smoke: deployment $K8S_NAMESPACE/$SMOKE_DEPLOYMENT_NAME (sa=$K8S_SA, $(expected_agent_identity))"
kubectl apply -f "$manifest" >/dev/null
kubectl rollout status "deployment/$SMOKE_DEPLOYMENT_NAME" -n "$K8S_NAMESPACE" \
  --timeout="$READY_TIMEOUT" >/dev/null 2>&1 || fail_smoke "smoke Deployment did not become Ready"
pod="$(kubectl get pods -n "$K8S_NAMESPACE" -l app=cost-lab-metadata-smoke \
  -o jsonpath='{range .items[?(@.status.containerStatuses[0].ready==true)]}{.metadata.name}{"\n"}{end}' \
  2>/dev/null | head -1)"
[ -n "$pod" ] || fail_smoke "no Ready smoke Pod"

vols="$(kubectl get pod "$pod" -n "$K8S_NAMESPACE" -o 'jsonpath={.spec.volumes[*].name}' 2>/dev/null || true)"
case " $vols " in
  *" $SPIFFE_VOLUME "*) ok "injected volume $SPIFFE_VOLUME present";;
  *) fail_smoke "injected volume $SPIFFE_VOLUME missing (Agent Identity/pod certificates not applied)";;
esac

# Body -> /dev/null inside the Pod; keep only digits; never echo raw output.
code="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- curl -sS -o /dev/null \
  -w '%{http_code}' --max-time 20 -H 'Metadata-Flavor: Google' "$TOKEN_URL" 2>/dev/null \
  | tr -cd '0-9' | tail -c 3 || true)"
if [ "$code" = 200 ]; then
  ok "PASS: metadata server issued a token to the Agent Identity workload (HTTP 200; token not shown)"
  echo PASS
  exit 0
fi
fail_smoke "metadata token request returned http=${code:-none}"
