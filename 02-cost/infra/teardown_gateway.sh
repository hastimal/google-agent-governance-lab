#!/usr/bin/env bash
# Remove ONLY the resources that setup_gateway.sh created (tracked in .state/created.txt),
# in reverse dependency order. Pre-existing resources it skipped are never deleted.
# Requires: CONFIRM_TEARDOWN=yes
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

[ "${CONFIRM_TEARDOWN:-}" = "yes" ] || die "refusing to tear down without CONFIRM_TEARDOWN=yes"
require_tools gcloud kubectl
require_config
print_config
[ -s "$STATE_FILE" ] || die "no lab-created resources recorded in $STATE_FILE; nothing to do"

log "Resources created by this lab:"
sed 's/^/    /' "$STATE_FILE"

FAILS=0
del() {  # del <state-key> <gcloud args...>
  local key=$1; shift
  if ! was_created_by_lab "$key"; then return 0; fi
  if gcloud "$@" --project="$PROJECT_ID" --quiet; then
    ok "deleted $key"
    grep -vxF "$key" "$STATE_FILE" > "$STATE_FILE.tmp" || true
    mv "$STATE_FILE.tmp" "$STATE_FILE"
  else
    warn "failed to delete $key (left in state file; re-run after fixing)"; FAILS=$((FAILS + 1))
  fi
}

log "Kubernetes namespace (label lab=cost-lab)"
if gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" >/dev/null 2>&1 \
  && [ "$(kubectl get ns "$K8S_NAMESPACE" -o jsonpath='{.metadata.labels.lab}' 2>/dev/null)" = "cost-lab" ]; then
  kubectl delete namespace "$K8S_NAMESPACE" --wait=false && ok "namespace $K8S_NAMESPACE"
else
  warn "namespace $K8S_NAMESPACE not found or not labelled lab=cost-lab; skipping"
fi

log "Token policies, Agent Gateway, SWP"
del "token-budget-policy:$BUDGET_POLICY_NAME" \
  alpha network-security token-budget-policies delete "$BUDGET_POLICY_NAME" --location="$REGION"
del "token-aggregation-policy:$AGG_POLICY_NAME" \
  alpha network-security token-aggregation-policies delete "$AGG_POLICY_NAME" --location="$REGION"
del "agent-gateway:$GATEWAY_NAME" \
  beta network-services agent-gateways delete "$GATEWAY_NAME" --location="$REGION"
del "swp:$SWP_NAME" network-services gateways delete "$SWP_NAME" --location="$REGION"
del "swp-policy:$SWP_POLICY_NAME" \
  network-security gateway-security-policies delete "$SWP_POLICY_NAME" --location="$REGION"

log "GKE and network"
del "cluster:$CLUSTER_NAME" container clusters delete "$CLUSTER_NAME" --region="$REGION"
del "subnet:$PROXY_SUBNET" compute networks subnets delete "$PROXY_SUBNET" --region="$REGION"
del "subnet:$SUBNET" compute networks subnets delete "$SUBNET" --region="$REGION"
del "network:$NETWORK" compute networks delete "$NETWORK"

rm -rf "$BUILD_DIR"
[ "$FAILS" -eq 0 ] || die "$FAILS deletion(s) failed; see warnings above"
[ -s "$STATE_FILE" ] || rm -f "$STATE_FILE"
log "Teardown complete."
