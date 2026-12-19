#!/usr/bin/env bash
# Optional live connectivity smoke check for the Ambient -> SWP -> Agent Gateway egress path.
#
# Deploys a temporary `plain-client` Deployment (no Agent Identity annotations, no Istio sidecar
# annotations, no credentials) inside the ambient-enrolled `cost-lab` namespace and executes an
# HTTPS HEAD/GET probe against the governed Vertex AI endpoint (`vertex_endpoint_host`) through
# Ambient egress -> GCPBackend -> Secure Web Proxy (frontend mTLS) -> Agent Gateway AuthzPolicy.
#
# Reports only the HTTP status code and TLS handshake result (PASS when TCP+TLS handshake
# completes with a non-000 HTTP response such as 401/403/404 from the unauthenticated endpoint;
# FAIL on HTTP 000 / connection reset / TLS failure). Never sends, reads, or prints credentials.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

READY_TIMEOUT="${PLAIN_READY_TIMEOUT:-180s}"
require_tools gcloud kubectl envsubst
require_config
validate_runtime_bound_token_mode
TARGET_HOST="${SWP_CONNECTIVITY_HOST:-$(vertex_endpoint_host)}"
TARGET_URL="https://${TARGET_HOST}/"

gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" >/dev/null 2>&1 || die "cannot get credentials for $CLUSTER_NAME"

mkdir -p "$BUILD_DIR"
manifest="$BUILD_DIR/plain_client_deployment.yaml"
render "$MANIFEST_DIR/plain_client_deployment.yaml" "$manifest"

cleanup() {
  kubectl delete deployment "$PLAIN_CLIENT_NAME" -n "$K8S_NAMESPACE" --ignore-not-found \
    --wait=false >/dev/null 2>&1 || true
  rm -f "$manifest"
}
trap cleanup EXIT

fail_check() {
  warn "FAIL: $1"
  echo FAIL
  exit 1
}

log "Ambient -> SWP connectivity check: deployment $K8S_NAMESPACE/$PLAIN_CLIENT_NAME -> $TARGET_URL"
kubectl apply -f "$manifest" >/dev/null
kubectl rollout status "deployment/$PLAIN_CLIENT_NAME" -n "$K8S_NAMESPACE" \
  --timeout="$READY_TIMEOUT" >/dev/null 2>&1 || fail_check "plain-client Deployment did not become Ready"
pod="$(kubectl get pods -n "$K8S_NAMESPACE" -l app=cost-lab-plain-client \
  -o jsonpath='{range .items[?(@.status.containerStatuses[0].ready==true)]}{.metadata.name}{"\n"}{end}' \
  2>/dev/null | head -1)"
[ -n "$pod" ] || fail_check "no Ready plain-client Pod"
ok "plain-client Ready (pod $pod)"

# Probe HTTPS through Ambient -> SWP -> Agent Gateway. Response body is discarded (-o /dev/null);
# only numeric HTTP code + SSL verify result are returned.
probe="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c client -- curl -sS -o /dev/null \
  -w 'http=%{http_code} ssl_verify=%{ssl_verify_result}' --max-time 20 "$TARGET_URL" 2>&1 || true)"
http_code="$(printf '%s' "$probe" | sed -n 's/.*http=\([0-9][0-9][0-9]\).*/\1/p' | tail -1)"
ssl_rc="$(printf '%s' "$probe" | sed -n 's/.*ssl_verify=\([0-9][0-9]*\).*/\1/p' | tail -1)"

if [ -z "$http_code" ] || [ "$http_code" = "000" ]; then
  # Sanitize any unexpected curl stderr to a single short line without headers/tokens
  short_err="$(printf '%s' "$probe" | tr '\n' ' ' | sed 's/http=.*//' | cut -c1-160)"
  fail_check "HTTPS request to $TARGET_HOST failed (http=${http_code:-000}, ssl_verify=${ssl_rc:-?}${short_err:+: $short_err})"
fi
if [ "${ssl_rc:-1}" != "0" ]; then
  fail_check "TLS verification to $TARGET_HOST returned ssl_verify_result=$ssl_rc (http=$http_code)"
fi

ok "PASS: Ambient plain-client reached $TARGET_HOST over HTTPS through SWP (http=$http_code, ssl_verify=$ssl_rc)"
echo PASS
