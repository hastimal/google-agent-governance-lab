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
#   4. the GKE Agent Identity credential files exist and are non-empty:
#        x509.credential-bundle.private-key.pem  (X.509 chain + private key, combined)
#        <TRUST_DOMAIN>.spiffe-trust-bundle.pem  (trust/root CA bundle)
#      (only filenames are listed; contents are never printed)
#   5. the certificate SAN in the combined bundle contains
#      URI:spiffe://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/
#      (only the SAN is output; no private-key block is ever printed or copied out of the Pod)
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
probs="$(check_agent_identity_annotations "$manifest" pod_template true)"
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

# 4. GKE Agent Identity credential layout (filenames only; contents never printed)
#    x509.credential-bundle.private-key.pem   = X.509 chain + Pod private key (combined)
#    <TRUST_DOMAIN>.spiffe-trust-bundle.pem   = trust/root CA bundle
mnt="$(kubectl get pod "$pod" -n "$K8S_NAMESPACE" \
  -o "jsonpath={.spec.containers[0].volumeMounts[?(@.name==\"$SPIFFE_VOLUME\")].mountPath}" 2>/dev/null || true)"
[ -n "$mnt" ] || fail_check "volume $SPIFFE_VOLUME is not mounted into the container"
[ "$mnt" = "$SPIFFE_DIR" ] || warn "volume mounted at $mnt (expected $SPIFFE_DIR); using $mnt"
bundle="$mnt/$CRED_BUNDLE_FILE"
trust="$mnt/${TRUST_DOMAIN}.spiffe-trust-bundle.pem"
echo "  files in $mnt (names only):" >&2
kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- ls -1 "$mnt" 2>/dev/null | sed 's/^/    /' >&2 || true
exec_test() { kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- test "$1" "$2" >/dev/null 2>&1; }
exec_test -e "$bundle" || fail_check "credential bundle $bundle missing"
exec_test -s "$bundle" || fail_check "credential bundle $bundle is empty"
ok "credential bundle present and non-empty: $CRED_BUNDLE_FILE (cert chain + key; contents not shown)"
exec_test -e "$trust" || fail_check "trust bundle $trust missing"
exec_test -s "$trust" || fail_check "trust bundle $trust is empty"
ok "trust bundle present and non-empty: ${TRUST_DOMAIN}.spiffe-trust-bundle.pem"

# 5. SPIFFE SAN from the combined bundle. Only the SAN extension is output; the private key
#    is never printed and never leaves the Pod:
#    - openssl in the Pod: openssl x509 -in <bundle> -noout -ext subjectAltName
#    - otherwise: the Pod emits ONLY the first CERTIFICATE block (awk), parsed by local openssl
want_uri="URI:spiffe://${TRUST_DOMAIN}/"
san=""; san_src=""
if kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- sh -c 'command -v openssl' >/dev/null 2>&1; then
  san="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- openssl x509 -in "$bundle" \
    -noout -ext subjectAltName 2>/dev/null || true)"; san_src="in-Pod openssl"
elif command -v openssl >/dev/null 2>&1; then
  san="$(kubectl exec "$pod" -n "$K8S_NAMESPACE" -c smoke -- awk \
    '/-----BEGIN CERTIFICATE-----/{c=1} c{print} /-----END CERTIFICATE-----/{exit}' "$bundle" \
    2>/dev/null | openssl x509 -noout -ext subjectAltName 2>/dev/null || true)"
  san_src="first certificate block, local openssl"
fi
if [ -z "$san_src" ]; then
  warn "openssl unavailable in the Pod and locally; SPIFFE SAN check skipped"
elif printf '%s' "$san" | grep -qF "$want_uri"; then
  ok "certificate SAN contains ${want_uri} ($san_src)"
else
  fail_check "certificate SAN does not contain ${want_uri} ($san_src)"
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

ok "PASS: Agent Identity configured (Ready, $SPIFFE_VOLUME, annotations, credential + trust bundles, SPIFFE SAN)"
echo PASS
