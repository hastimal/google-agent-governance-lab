#!/usr/bin/env bash
# Verify the 02-cost Agent Gateway infrastructure. Read-only; never creates or deletes.
# Exits non-zero if any check fails.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

FAILS=0
pass() { ok "$*"; }
fail() { printf '  \033[31m✘\033[0m %s\n' "$*" >&2; FAILS=$((FAILS + 1)); }
skipped() { printf '  \033[33m⊘\033[0m %s\n' "$*" >&2; }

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
validate_enforcement_mode
[ "$ENFORCEMENT_MODE" = lab ] && lab_mode_banner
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
ver="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" --format='value(currentMasterVersion)' 2>/dev/null || true)"
chan="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" --format='value(releaseChannel.channel)' 2>/dev/null || true)"
if [ -n "$ver" ] && ver_ge "$ver" "$MIN_GKE_VERSION"; then pass "GKE version $ver >= $MIN_GKE_VERSION"
else fail "GKE version '${ver:-unknown}' < required $MIN_GKE_VERSION"; fi
if [ "$(echo "$chan" | tr '[:upper:]' '[:lower:]')" = "$RELEASE_CHANNEL" ]; then pass "release channel $chan"
else fail "release channel '${chan:-none}' != ${RELEASE_CHANNEL}"; fi
dp="$(cluster_field networkConfig.datapathProvider)"
[ "$dp" = ADVANCED_DATAPATH ] && pass "Dataplane V2 enabled" \
  || fail "Dataplane V2 not enabled (datapathProvider='${dp:-legacy}')"
wi="$(cluster_field workloadIdentityConfig.workloadPool)"
[ "$wi" = "${PROJECT_ID}.svc.id.goog" ] && pass "Workload Identity pool $wi" \
  || fail "Workload Identity not enabled (workloadPool='${wi}')"
gwapi="$(cluster_field networkConfig.gatewayApiConfig.channel)"
[ -n "$gwapi" ] && pass "Gateway API channel $gwapi" || warn "Gateway API not reported as enabled"
fleet="$(cluster_field fleet.project)"
[ -n "$fleet" ] && pass "Fleet membership (project $fleet)" || warn "cluster not registered to a fleet"
nodes="$(gcloud container node-pools list --cluster="$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" --format='value(config.machineType,initialNodeCount,locations)' 2>/dev/null | head -1)"
[ -n "$nodes" ] && pass "node pool: $nodes (lab default: $MACHINE_TYPE x$NUM_NODES in $NODE_ZONE)"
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
    svc="$(cluster_field servicesIpv4Cidr)"; pods="$(cluster_field clusterIpv4Cidr)"
    # metadata server first: Workload Identity (ADC) breaks if it is redirected to the SWP
    for c in $GKE_METADATA_CIDR $svc $pods $SUBNET_RANGE $PROXY_SUBNET_RANGE; do
      case " $excl " in *" $c "*) pass "excluded from proxy: $c";;
        *) fail "internal CIDR $c not in excludeCIDRRanges";; esac
    done
  else
    fail "GCPEgressPolicy $K8S_NAMESPACE/$EGRESS_POLICY_NAME missing"
  fi

  kinds="$(kubectl api-resources --api-group=networking.gke.io -o name 2>/dev/null || true)"
  if echo "$kinds" | grep -q '^gcpbackends\.' && echo "$kinds" | grep -q '^gcpegresspolicies\.'; then
    pass "ambient CRDs served (GCPBackend, GCPEgressPolicy)"
  else fail "ambient CRDs not served: GKE ambient networking not enabled"; fi
fi

log "Runner Deployment (rendering, Agent Identity, Agent Registry label)"
runner_vars
resolve_project_number
pass "project number resolved: $PROJECT_NUMBER (Agent Identity domain agents.global.proj-$PROJECT_NUMBER.system.id.goog)"
IMAGE="${IMAGE:-example.invalid/cost-lab:verify}"
mkdir -p "$BUILD_DIR"
dep="$BUILD_DIR/runner-verify.yaml"
render "$MANIFEST_DIR/runner_deployment.yaml" "$dep"
probs="$(check_runner_deployment "$dep")"
if [ -z "$probs" ]; then
  pass "runner Deployment $RUNNER_NAME renders correctly: namespace $K8S_NAMESPACE, serviceAccount $K8S_SA, replicas 1, idle (sleep infinity), regional_endpoint, no API key"
  pass "Agent Registry label $AGENT_REGISTRY_LABEL=AGENT present"
else
  while IFS= read -r l; do [ -n "$l" ] && fail "runner Deployment: $l"; done <<< "$probs"
fi
probs="$(check_agent_identity_annotations "$dep" pod_template)"
if [ -z "$probs" ]; then
  pass "runner pod template has Agent Identity annotations ($(expected_agent_identity), inject-podcertificates=true)"
else
  while IFS= read -r l; do [ -n "$l" ] && fail "runner Agent Identity: $l"; done <<< "$probs"
fi
if [ "${K8S_OK:-no}" = yes ]; then
  if kubectl apply --dry-run=server -f "$dep" >/dev/null 2>&1; then
    pass "server-side dry-run: runner Deployment is admissible in ambient namespace $K8S_NAMESPACE"
  else fail "server-side dry-run of the runner Deployment failed in $K8S_NAMESPACE"; fi
  if kubectl get deployment "$RUNNER_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1; then
    avail="$(kubectl get deployment "$RUNNER_NAME" -n "$K8S_NAMESPACE" -o 'jsonpath={.status.availableReplicas}' 2>/dev/null || true)"
    if [ "${avail:-0}" -ge 1 ] 2>/dev/null; then pass "runner Deployment $RUNNER_NAME is Ready ($avail available)"
    else fail "runner Deployment $RUNNER_NAME exists but is not Ready (kubectl describe deploy $RUNNER_NAME -n $K8S_NAMESPACE)"; fi
  else
    warn "runner Deployment not created yet (run_governed.sh applies it and waits for Ready)"
  fi
fi
rm -f "$dep"
if gcloud projects get-iam-policy "$PROJECT_ID" --format=json 2>/dev/null | grep -qF "$(wi_principal)"; then
  pass "Workload Identity principal has an IAM binding (roles/aiplatform.user expected)"
else fail "no IAM binding for $(wi_principal)"; fi
if [ "${VERIFY_METADATA_SMOKE:-no}" = yes ] && [ "${K8S_OK:-no}" = yes ]; then
  if "$INFRA_DIR/check_metadata_auth.sh" >/dev/null; then
    pass "Agent Identity check: Ready, $SPIFFE_VOLUME, annotations, credential + trust bundles, SPIFFE SAN (metadata token is diagnostic only)"
  else fail "Agent Identity check FAILED (run check_metadata_auth.sh for details)"; fi
else
  warn "Agent Identity runtime check not run (creates a temporary Deployment; VERIFY_METADATA_SMOKE=yes or ./check_metadata_auth.sh)"
fi
if [ -s "$IMAGE_FILE" ]; then pass "image recorded: $(cat "$IMAGE_FILE")"
else warn "no image recorded yet; run build_and_push.sh"; fi

log "Secure Web Proxy"
mkdir -p "$BUILD_DIR"
pol_file="$BUILD_DIR/verify-swp-policy.yaml"; rule_file="$BUILD_DIR/verify-swp-rule.yaml"
rm -f "$pol_file" "$rule_file"
if swp_policy_export "$pol_file"; then
  pass "SWP policy $SWP_POLICY_NAME exists (export)"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" policy "$pol_file" --project "$PROJECT_ID" \
      --region "$REGION" --name "$SWP_POLICY_NAME")"; then
    pass "SWP policy name/location = projects/$PROJECT_ID/locations/$REGION/gatewaySecurityPolicies/$SWP_POLICY_NAME"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "SWP policy: $l"; done <<< "$probs"
  fi
elif swp_policy_exists; then
  warn "SWP policy export failed but list shows $SWP_POLICY_NAME; content not verified"
  fail "SWP policy $SWP_POLICY_NAME could not be exported for verification"
else
  fail "SWP policy $SWP_POLICY_NAME not found in $REGION"
fi
if swp_rule_export allow-gemini "$rule_file"; then
  pass "SWP rule allow-gemini exists (export)"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" rule "$rule_file" --project "$PROJECT_ID" \
      --region "$REGION" --policy "$SWP_POLICY_NAME" --name allow-gemini)"; then
    pass "SWP rule allow-gemini: ALLOW, enabled, host() == '${REGION}-aiplatform.googleapis.com'"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "SWP rule allow-gemini: $l"; done <<< "$probs"
  fi
else
  fail "SWP rule allow-gemini not found in policy $SWP_POLICY_NAME"
fi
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
  mkdir -p "$BUILD_DIR"; printf '%s' "$gw_json" > "$BUILD_DIR/verify-agent-gateway.json"
  if probs="$(gateway_backed_by_swp "$BUILD_DIR/verify-agent-gateway.json")"; then
    pass "gateway references $SWP_NAME (${probs#OK })"
  else fail "gateway: $probs"; fi
fi

log "Token management policies (enforcement mode: $ENFORCEMENT_MODE)"
verify_token_policies

echo
if [ "$FAILS" -eq 0 ]; then
  log "All checks passed. Infrastructure looks correct (enforcement mode: $ENFORCEMENT_MODE)."
  if [ "$ENFORCEMENT_MODE" = lab ]; then echo "  $LAB_MODE_WARNING"; fi
  echo "  This does NOT prove enforcement; run the first governed live run checklist"
  echo "  (02-cost/policies/README.md section 6)."
else
  die "$FAILS check(s) failed"
fi
