#!/usr/bin/env bash
# Agent Identity check for the governed workload (Deployment-based).
#
# Creates a temporary Deployment in the ambient namespace using service account K8S_SA and the
# SAME Agent Identity annotations as the runner, then validates (hard requirements):
#   1. the Deployment becomes Ready
#   2. the Pod has the injected `gke-workload-spiffe-credentials` volume
#   3. the live Pod carries the required annotations:
#        iam.gke.io/spiffe-identity-type=agent-identity
#        iam.gke.io/identity=spiffe://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/*
#        iam.gke.io/inject-podcertificates=true
#   4. certificate AND key material exist (non-empty) in the injected volume
#      (only file NAMES and sizes are checked; contents are never printed)
#   5. if `openssl` is available locally: the certificate SAN contains the expected SPIFFE trust
#      domain (the PUBLIC certificate is parsed; the private key is never read)
# Diagnostic only (never fails the check):
#   6. a direct metadata-server token request; reported as INFO/WARN. It is not required to
#      prove the governed Agent Gateway egress path. The token body is discarded in the Pod.
# The Deployment is always deleted (trap). Exit: 0 PASS, 1 FAIL.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

READY_TIMEOUT="${SMOKE_READY_TIMEOUT:-180s}"
TOKEN_URL="http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token"
require_tools gcloud kubectl envsubst
require_config
resolve_project_number
TRUST_DOMAIN="agents.global.proj-${PROJECT_NUMBER}.system.id.goog"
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

fail_check() {
  warn "FAIL: $1"
  echo FAIL
  exit 1
}

log "Agent Identity check: deployment $K8S_NAMESPACE/$SMOKE_DEPLOYMENT_NAME (sa=$K8S_SA, trust domain $TRUST_DOMAIN)"
kubectl apply -f "$manifest" >/dev/null

# 1. Ready
kubectl rollout status "deployment/$SMOKE_DEPLOYMENT_NAME" -n "$K8S_NAMESPACE" \
  --timeout="$READY_TIMEOUT" >/dev/null 2>&1 || fail_check "smoke Deployment did not become Ready"
pod="$(kubectl get pods -n "$K8S_NAMESPACE" -l app=cost-lab-metadata-smoke \
  -o jsonpath='{range .items[?(@.status.containerStatuses[0].ready==true)]}{.metadata.name}{"\n"}{end}' \
  2>/dev/null | head -1)"
[ -n "$pod" ] || fail_check "no Ready smoke Pod"
ok "Deployment Ready (pod $pod)"

# 2. injected volume
vols="$(kubectl get pod "$pod" -n "$K8S_NAMESPACE" -o 'jsonpath={.spec.volumes[*].name}' 2>/dev/null || true)"
case " $vols " in
  *" $SPIFFE_VOLUME "*) ok "injected volume $SPIFFE_VOLUME present";;
  *) fail_check "injected volume $SPIFFE_VOLUME missing (Agent Identity / pod certificates not applied)";;
esac

# 3. annotations on the LIVE pod (admission may mutate; check what actually runs)
ann() { kubectl get pod "$pod" -n "$K8S_NAMESPACE" -o "jsonpath={.metadata.annotations.$1}" 2>/dev/null || true; }
want_ident="spiffe://${TRUST_DOMAIN}/*"
got_type="$(ann 'iam\.gke\.io/spiffe-identity-type')"
got_ident="$(ann 'iam\.gke\.io/identity')"
got_inject="$(ann 'iam\.gke\.io/inject-podcertificates')"
[ "$got_type" = agent-identity ] || fail_check "annotation iam.gke.io/spiffe-identity-type='$got_type' (want agent-identity)"
[ "$got_ident" = "$want_ident" ] || fail_check "annotation iam.gke.io/identity='$got_ident' (want $want_ident)"
[ "$got_inject" = true ] || fail_check "annotation iam.gke.io/inject-podcertificates='$got_inject' (want true)"
ok "annotations: spiffe-identity-type=agent-identity, identity=$want_ident, inject-podcertificates=true"

# 4. certificate + key material present (names/sizes only)
mnt="$(kubectl get pod "$pod" -n "$K8S_NAMESPACE" \
  -o "jsonpath={.spec.containers[0].volumeMounts[?(@.name==\"$SPIFFE_VOLUME\")].mountPath}" 2>/dev/null || true)"
[ -n "$mnt" ] || fail_check "volume $SPIFFE_VOLUME is not mounted into the container"
# Lists names of non-empty files (incl. symlinked projected files); never reads contents.
files="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- sh -c \
  'find "$1" -maxdepth 3 \( -type f -o -type l \) 2>/dev/null | while read -r f; do [ -s "$f" ] && echo "$f"; done' \
  _ "$mnt" 2>/dev/null || true)"
cert="$(printf '%s\n' "$files" | grep -iE '(cert|crt|chain)' | grep -viE 'key' | head -1 || true)"
key="$(printf '%s\n' "$files" | grep -iE 'key' | head -1 || true)"
[ -n "$cert" ] || fail_check "no non-empty certificate file found under $mnt"
[ -n "$key" ] || fail_check "no non-empty private-key file found under $mnt"
ok "certificate material present: $(basename "$cert"); key material present: $(basename "$key") (contents not shown)"

# 5. optional SAN check on the PUBLIC certificate
if command -v openssl >/dev/null 2>&1; then
  san="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- cat "$cert" 2>/dev/null \
    | openssl x509 -noout -ext subjectAltName 2>/dev/null || true)"
  if printf '%s' "$san" | grep -q "spiffe://${TRUST_DOMAIN}"; then
    ok "certificate SAN contains SPIFFE trust domain spiffe://${TRUST_DOMAIN}"
  else
    fail_check "certificate SAN does not contain spiffe://${TRUST_DOMAIN}"
  fi
else
  warn "openssl not installed locally; SAN trust-domain check skipped"
fi

# 6. diagnostic only: direct metadata token (body discarded in the Pod; digits only)
code="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- curl -sS -o /dev/null \
  -w '%{http_code}' --max-time 20 -H 'Metadata-Flavor: Google' "$TOKEN_URL" 2>/dev/null \
  | tr -cd '0-9' | tail -c 3 || true)"
if [ "$code" = 200 ]; then
  ok "diagnostic: direct metadata token request returned HTTP 200 (token not shown)"
else
  warn "diagnostic only: direct metadata token request returned http=${code:-none}; this is NOT"
  echo "  required to prove the governed Agent Gateway egress path and does not fail this check." >&2
fi

ok "PASS: Agent Identity configured (Ready, $SPIFFE_VOLUME, annotations, cert/key material)"
echo PASS
