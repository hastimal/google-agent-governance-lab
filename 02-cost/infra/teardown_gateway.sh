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
resolve_project_number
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

log "Kubernetes resources (lab-created AND labelled lab=cost-lab only)"
# k8s_del <state-key> <kind> <name> [namespaced]
k8s_del() {
  local key=$1 kind=$2 name=$3 nsflag=""
  was_created_by_lab "$key" || return 0
  [ "${4:-}" = namespaced ] && nsflag="-n $K8S_NAMESPACE"
  # shellcheck disable=SC2086
  if [ "$(kubectl get "$kind" "$name" $nsflag -o jsonpath='{.metadata.labels.lab}' 2>/dev/null)" \
      != "cost-lab" ]; then
    warn "$kind/$name not found or not labelled lab=cost-lab; skipping"
  # shellcheck disable=SC2086
  elif kubectl delete "$kind" "$name" $nsflag --wait=true; then
    ok "deleted $kind/$name"
  else
    warn "failed to delete $kind/$name"; FAILS=$((FAILS + 1)); return 0
  fi
  grep -vxF "$key" "$STATE_FILE" > "$STATE_FILE.tmp" || true
  mv "$STATE_FILE.tmp" "$STATE_FILE"
}
if gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" >/dev/null 2>&1; then
  # Runner, smoke, and plain-client Deployments are always lab-managed temporary/runtime objects.
  kubectl delete deployment -n "$K8S_NAMESPACE" -l lab=cost-lab,app=cost-lab-runner \
    --ignore-not-found >/dev/null 2>&1 && ok "runner Deployment removed" || true
  kubectl delete deployment -n "$K8S_NAMESPACE" -l lab=cost-lab,app=cost-lab-metadata-smoke \
    --ignore-not-found >/dev/null 2>&1 || true
  kubectl delete deployment -n "$K8S_NAMESPACE" -l lab=cost-lab,app=cost-lab-plain-client \
    --ignore-not-found >/dev/null 2>&1 || true
  # Egress policy before backend (policy references backend), namespace last.
  k8s_del "k8s-gcpegresspolicy:$EGRESS_POLICY_NAME" gcpegresspolicy "$EGRESS_POLICY_NAME" namespaced
  k8s_del "k8s-gcpbackend:$SWP_BACKEND_NAME" gcpbackend "$SWP_BACKEND_NAME" namespaced
  k8s_del "k8s-namespace:$K8S_NAMESPACE" namespace "$K8S_NAMESPACE"
else
  warn "cluster $CLUSTER_NAME not reachable; skipping Kubernetes resources"
fi

log "Workload Identity / Agent Identity IAM bindings, Artifact Registry"
if was_created_by_lab "iam-binding-agent-identity:roles/aiplatform.user"; then
  if gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="$(agent_identity_principal)" \
      --role=roles/aiplatform.user --condition=None >/dev/null; then
    ok "removed roles/aiplatform.user from $(agent_identity_principal)"
    grep -vxF "iam-binding-agent-identity:roles/aiplatform.user" "$STATE_FILE" > "$STATE_FILE.tmp" || true
    mv "$STATE_FILE.tmp" "$STATE_FILE"
  else warn "failed to remove Agent Identity IAM binding"; FAILS=$((FAILS + 1)); fi
fi
if was_created_by_lab "iam-binding:roles/aiplatform.user"; then
  if gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="$(wi_principal)" \
      --role=roles/aiplatform.user --condition=None >/dev/null; then
    ok "removed roles/aiplatform.user from $(wi_principal)"
    grep -vxF "iam-binding:roles/aiplatform.user" "$STATE_FILE" > "$STATE_FILE.tmp" || true
    mv "$STATE_FILE.tmp" "$STATE_FILE"
  else warn "failed to remove IAM binding"; FAILS=$((FAILS + 1)); fi
fi
del "ar-repo:$AR_REPO" artifacts repositories delete "$AR_REPO" --location="$REGION"
rm -f "$IMAGE_FILE"

log "Token policies, AuthzPolicy, Agent Gateway, SWP, and SWP mTLS prerequisites"
# Token policies: gcloud alpha first, REST v1alpha1 fallback (same as setup).
del_policy() {  # del_policy <state-key> <kind> <name>
  was_created_by_lab "$1" || return 0
  if "$LAB_PYTHON" "$INFRA_DIR/token_policy.py" delete --kind "$2" --name "$3" \
      --project "$PROJECT_ID" --location "$REGION" >/dev/null; then
    ok "deleted $1"
    grep -vxF "$1" "$STATE_FILE" > "$STATE_FILE.tmp" || true
    mv "$STATE_FILE.tmp" "$STATE_FILE"
  else
    warn "failed to delete $1 (left in state file; re-run after fixing)"; FAILS=$((FAILS + 1))
  fi
}
del_policy "token-budget-policy:$BUDGET_POLICY_NAME" budget "$BUDGET_POLICY_NAME"
del_policy "token-aggregation-policy:$AGG_POLICY_NAME" aggregation "$AGG_POLICY_NAME"
del "authz-policy:$AUTHZ_POLICY_NAME" \
  beta network-security authz-policies delete "$AUTHZ_POLICY_NAME" --location="$REGION"
del "agent-gateway:$GATEWAY_NAME" \
  beta network-services agent-gateways delete "$GATEWAY_NAME" --location="$REGION"
del "swp:$SWP_NAME" network-services gateways delete "$SWP_NAME" --location="$REGION"
del "swp-policy:$SWP_POLICY_NAME" \
  network-security gateway-security-policies delete "$SWP_POLICY_NAME" --location="$REGION"
del "tls-inspection-policy:$TLS_INSPECTION_POLICY_NAME" \
  network-security tls-inspection-policies delete "$TLS_INSPECTION_POLICY_NAME" --location="$REGION"
del "server-tls-policy:$SERVER_TLS_POLICY_NAME" \
  network-security server-tls-policies delete "$SERVER_TLS_POLICY_NAME" --location="$REGION"
del "trust-config:$TRUST_CONFIG_NAME" \
  certificate-manager trust-configs delete "$TRUST_CONFIG_NAME" --location="$REGION"
del "cm-cert:$SWP_CERT_NAME" \
  certificate-manager certificates delete "$SWP_CERT_NAME" --location="$REGION"
if was_created_by_lab "ca-root:$SWP_ROOT_CA"; then
  # Private CA roots must be disabled before deletion.
  gcloud privateca roots disable "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" --location="$REGION" \
    --ignore-dependent-resources --project="$PROJECT_ID" --quiet >/dev/null 2>&1 || true
  del "ca-root:$SWP_ROOT_CA" privateca roots delete "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" \
    --location="$REGION" --ignore-active-certificates --skip-grace-period --ignore-dependent-resources
fi
del "ca-pool:$SWP_CA_POOL" privateca pools delete "$SWP_CA_POOL" --location="$REGION"

log "GKE and network"
del "cluster:$CLUSTER_NAME" container clusters delete "$CLUSTER_NAME" --region="$REGION"
del "subnet:$PROXY_SUBNET" compute networks subnets delete "$PROXY_SUBNET" --region="$REGION"
del "subnet:$SUBNET" compute networks subnets delete "$SUBNET" --region="$REGION"
del "network:$NETWORK" compute networks delete "$NETWORK"

rm -rf "$BUILD_DIR"
[ "$FAILS" -eq 0 ] || die "$FAILS deletion(s) failed; see warnings above"
[ -s "$STATE_FILE" ] || rm -f "$STATE_FILE"
log "Teardown complete."
