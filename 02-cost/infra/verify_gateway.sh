#!/usr/bin/env bash
# Verify the 02-cost Agent Gateway infrastructure. Read-only; never creates or deletes.
# Exits non-zero if any check fails.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

FAILS=0
pass() { ok "$*"; }
fail() { printf '  \033[31m✘\033[0m %s\n' "$*" >&2; FAILS=$((FAILS + 1)); }

# check <label> <gcloud args...>: resource describe must succeed
check() {
  local label=$1; shift
  if gcloud "$@" --project="$PROJECT_ID" --format='value(name)' >/dev/null 2>&1; then
    pass "$label"
  else
    fail "$label (not found or no permission)"
  fi
}

log "Preflight"
require_tools gcloud kubectl
require_config
print_config

log "APIs enabled"
enabled="$(gcloud services list --enabled --project="$PROJECT_ID" --format='value(config.name)')"
for api in $REQUIRED_APIS; do
  if printf '%s\n' "$enabled" | grep -qxF "$api"; then pass "$api"; else fail "$api not enabled"; fi
done

log "Network"
check "network $NETWORK" compute networks describe "$NETWORK"
check "subnet $SUBNET ($REGION)" compute networks subnets describe "$SUBNET" --region="$REGION"
check "proxy-only subnet $PROXY_SUBNET ($REGION)" \
  compute networks subnets describe "$PROXY_SUBNET" --region="$REGION"

log "GKE cluster reachable"
if gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" --project="$PROJECT_ID" \
    --format='value(status)' 2>/dev/null | grep -qx RUNNING; then
  pass "cluster $CLUSTER_NAME is RUNNING in $REGION"
  if gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
      --project="$PROJECT_ID" >/dev/null 2>&1 && kubectl get --raw=/readyz >/dev/null 2>&1; then
    pass "kubectl can reach the API server"
    if kubectl get serviceaccount "$K8S_SA" -n "$K8S_NAMESPACE" >/dev/null 2>&1; then
      pass "serviceaccount $K8S_NAMESPACE/$K8S_SA"
    else fail "serviceaccount $K8S_NAMESPACE/$K8S_SA missing"; fi
    K8S_OK=yes
  else
    fail "kubectl cannot reach cluster $CLUSTER_NAME"
  fi
else
  fail "cluster $CLUSTER_NAME not found or not RUNNING in $REGION"
fi

log "Ambient egress wiring"
if [ "${K8S_OK:-no}" != yes ]; then
  fail "skipped: cluster not reachable"
else
  mode="$(kubectl get namespace "$K8S_NAMESPACE" \
    -o "jsonpath={.metadata.labels.networking\.gke\.io/dataplane-mode}" 2>/dev/null || true)"
  if [ "$mode" = ambient ]; then pass "namespace $K8S_NAMESPACE is ambient-enabled"
  else fail "namespace $K8S_NAMESPACE missing ${AMBIENT_LABEL}=ambient (got '${mode}')"; fi

  uris="$(kubectl get gcpbackend "$SWP_BACKEND_NAME" -n "$K8S_NAMESPACE" \
    -o 'jsonpath={.spec.serviceUris[*]}' 2>/dev/null || true)"
  if kubectl get gcpbackend "$SWP_BACKEND_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1; then
    pass "GCPBackend $K8S_NAMESPACE/$SWP_BACKEND_NAME exists"
    case " $uris " in
      *" $(swp_service_uri) "*) pass "GCPBackend points to $(swp_service_uri)";;
      *) fail "GCPBackend serviceUris '$uris' do not include $(swp_service_uri)";;
    esac
  else
    fail "GCPBackend $K8S_NAMESPACE/$SWP_BACKEND_NAME missing"
  fi

  if kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1; then
    pass "GCPEgressPolicy $K8S_NAMESPACE/$EGRESS_POLICY_NAME exists"
    ref="$(kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" \
      -o 'jsonpath={.spec.proxyRef.kind}/{.spec.proxyRef.name}' 2>/dev/null || true)"
    if [ "$ref" = "GCPBackend/$SWP_BACKEND_NAME" ]; then
      pass "GCPEgressPolicy references GCPBackend/$SWP_BACKEND_NAME"
    else fail "GCPEgressPolicy proxyRef is '$ref', expected GCPBackend/$SWP_BACKEND_NAME"; fi
    excl="$(kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" \
      -o 'jsonpath={.spec.to.excludeCIDRRanges[*]}' 2>/dev/null || true)"
    svc="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
      --project="$PROJECT_ID" --format='value(servicesIpv4Cidr)' 2>/dev/null || true)"
    for c in $svc $SUBNET_RANGE; do
      case " $excl " in *" $c "*) pass "excluded from proxy: $c";;
        *) fail "internal CIDR $c not in excludeCIDRRanges";; esac
    done
  else
    fail "GCPEgressPolicy $K8S_NAMESPACE/$EGRESS_POLICY_NAME missing"
  fi
fi

log "Secure Web Proxy"
check "SWP policy $SWP_POLICY_NAME" \
  network-security gateway-security-policies describe "$SWP_POLICY_NAME" --location="$REGION"
check "SWP rule allow-gemini" network-security gateway-security-policies rules describe \
  allow-gemini --gateway-security-policy="$SWP_POLICY_NAME" --location="$REGION"
if gcloud network-services gateways describe "$SWP_NAME" --location="$REGION" \
    --project="$PROJECT_ID" --format='value(type)' 2>/dev/null | grep -qx SECURE_WEB_GATEWAY; then
  pass "SWP $SWP_NAME (type SECURE_WEB_GATEWAY, $REGION)"
else
  fail "SWP $SWP_NAME not found as SECURE_WEB_GATEWAY in $REGION"
fi

log "Self-managed Agent Gateway"
gw_json="$(gcloud beta network-services agent-gateways describe "$GATEWAY_NAME" \
  --location="$REGION" --project="$PROJECT_ID" --format=json 2>/dev/null || true)"
if [ -z "$gw_json" ]; then
  fail "Agent Gateway $GATEWAY_NAME not found in $REGION"
else
  pass "Agent Gateway $GATEWAY_NAME exists in $REGION"
  if printf '%s' "$gw_json" | grep -q '"selfManaged"'; then pass "gateway is selfManaged"
  else fail "gateway is not selfManaged (token policies require selfManaged)"; fi
  swp_uri="projects/${PROJECT_ID}/locations/${REGION}/gateways/${SWP_NAME}"
  if printf '%s' "$gw_json" | grep -q "$swp_uri"; then pass "gateway is backed by $SWP_NAME"
  else fail "gateway does not reference $swp_uri"; fi
fi

log "Token management policies"
target="agentGateways/${GATEWAY_NAME}"
for kind in token-aggregation-policies:"$AGG_POLICY_NAME" token-budget-policies:"$BUDGET_POLICY_NAME"; do
  res="${kind%%:*}"; name="${kind#*:}"
  pj="$(gcloud alpha network-security "$res" describe "$name" --location="$REGION" \
    --project="$PROJECT_ID" --format=json 2>/dev/null || true)"
  if [ -z "$pj" ]; then fail "$res/$name not found in $REGION"; continue; fi
  pass "$res/$name exists in $REGION"
  if printf '%s' "$pj" | grep -q "locations/${REGION}/${target}"; then
    pass "$name targets ${target} in ${REGION}"
  else
    fail "$name does not target locations/${REGION}/${target}"
  fi
done
bj="$(gcloud alpha network-security token-budget-policies describe "$BUDGET_POLICY_NAME" \
  --location="$REGION" --project="$PROJECT_ID" --format=json 2>/dev/null || true)"
for pool in pool-normal pool-repetitive pool-retry pool-runaway; do
  if printf '%s' "$bj" | grep -q "\"$pool\""; then pass "budget pool $pool"
  else fail "budget pool $pool missing"; fi
done

echo
if [ "$FAILS" -eq 0 ]; then
  log "All checks passed. Infrastructure looks correct."
  echo "  This does NOT prove enforcement; run the first governed live run checklist"
  echo "  (02-cost/policies/README.md section 6)."
else
  die "$FAILS check(s) failed"
fi
