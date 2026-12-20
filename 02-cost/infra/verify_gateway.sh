#!/usr/bin/env bash
# Verify the 02-cost Agent Gateway infrastructure. Read-only; never creates or deletes
# (unless optional VERIFY_METADATA_SMOKE=yes or VERIFY_SWP_CONNECTIVITY=yes temporary Deployment
# smoke checks are explicitly requested). Exits non-zero if any check fails.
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
validate_runtime_bound_token_mode
validate_identity_mode
[ "$ENFORCEMENT_MODE" = lab ] && lab_mode_banner
[ "$IDENTITY_MODE" = agent ] && agent_identity_mode_banner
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

log "Workload Identity shared CA & SWP mTLS prerequisites"
mkdir -p "$BUILD_DIR"
resolve_project_number
pass "project number resolved: $PROJECT_NUMBER (Agent Identity domain agents.global.proj-$PROJECT_NUMBER.system.id.goog)"
wi_ca_file="$BUILD_DIR/verify-wi-ca.yaml"
if gcloud iam workload-identity-pools describe "${PROJECT_ID}.svc.id.goog" --location=global \
    --project="$PROJECT_ID" --format='yaml(inlineCertificateIssuanceConfig)' > "$wi_ca_file" 2>/dev/null; then
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" shared-ca "$wi_ca_file")"; then
    pass "Workload Identity pool ${PROJECT_ID}.svc.id.goog has inlineCertificateIssuanceConfig.useDefaultSharedCa=true"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "Workload Identity shared CA: $l"; done <<< "$probs"
  fi
else
  fail "Workload Identity pool ${PROJECT_ID}.svc.id.goog could not be described"
fi

check "Private CA pool $SWP_CA_POOL ($REGION)" \
  privateca pools describe "$SWP_CA_POOL" --location="$REGION"
check "Private CA root $SWP_ROOT_CA ($SWP_CA_POOL)" \
  privateca roots describe "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" --location="$REGION"
check "Certificate Manager SWP certificate $SWP_CERT_NAME ($REGION)" \
  certificate-manager certificates describe "$SWP_CERT_NAME" --location="$REGION"

tc_file="$BUILD_DIR/verify-trust-config.json"
if gcloud certificate-manager trust-configs describe "$TRUST_CONFIG_NAME" --location="$REGION" \
    --project="$PROJECT_ID" --format=json > "$tc_file" 2>/dev/null; then
  pass "Certificate Manager TrustConfig $TRUST_CONFIG_NAME exists in $REGION"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" trust-config "$tc_file" --project "$PROJECT_ID" \
      --region "$REGION" --name "$TRUST_CONFIG_NAME" --project-number "$PROJECT_NUMBER")"; then
    pass "TrustConfig $TRUST_CONFIG_NAME contains valid PEM trust anchor(s)"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "TrustConfig: $l"; done <<< "$probs"
  fi
else
  fail "Certificate Manager TrustConfig $TRUST_CONFIG_NAME not found in $REGION"
fi

stp_file="$BUILD_DIR/verify-server-tls.json"
if gcloud network-security server-tls-policies describe "$SERVER_TLS_POLICY_NAME" \
    --location="$REGION" --project="$PROJECT_ID" --format=json > "$stp_file" 2>/dev/null; then
  pass "ServerTlsPolicy $SERVER_TLS_POLICY_NAME exists in $REGION"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" server-tls-policy "$stp_file" \
      --project "$PROJECT_ID" --region "$REGION" --name "$SERVER_TLS_POLICY_NAME" \
      --trust-config "$TRUST_CONFIG_NAME" --project-number "$PROJECT_NUMBER")"; then
    pass "ServerTlsPolicy $SERVER_TLS_POLICY_NAME: allowOpen=false, ALLOW_INVALID_OR_MISSING_CLIENT_CERT, trustConfigs/$TRUST_CONFIG_NAME"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "ServerTlsPolicy: $l"; done <<< "$probs"
  fi
else
  fail "ServerTlsPolicy $SERVER_TLS_POLICY_NAME not found in $REGION"
fi

tip_file="$BUILD_DIR/verify-tls-inspection-list.json"
if gcloud network-security tls-inspection-policies list --location="$REGION" \
    --project="$PROJECT_ID" --format=json > "$tip_file" 2>/dev/null; then
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" tls-inspection-list "$tip_file" \
      --project "$PROJECT_ID" --region "$REGION" --name "$TLS_INSPECTION_POLICY_NAME" \
      --ca-pool "$SWP_CA_POOL" --project-number "$PROJECT_NUMBER")"; then
    pass "TlsInspectionPolicy $TLS_INSPECTION_POLICY_NAME exists in $REGION (caPool -> caPools/$SWP_CA_POOL)"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "TlsInspectionPolicy: $l"; done <<< "$probs"
  fi
else
  fail "TlsInspectionPolicy list failed in $REGION (permission or API error)"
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
    # Lab explicit metadata exclusion (169.254.169.254/32) + cluster/VPC internal ranges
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

log "Runner Deployment (identity_mode=$IDENTITY_MODE, rendering, Agent Registry label, no dead Istio annotation)"
runner_vars
IMAGE="${IMAGE:-example.invalid/cost-lab:verify}"
dep="$BUILD_DIR/runner-verify.yaml"
smoke_dep="$BUILD_DIR/smoke-verify.yaml"
plain_dep="$BUILD_DIR/plain-verify.yaml"
render "$MANIFEST_DIR/runner_deployment.yaml" "$dep"
render "$MANIFEST_DIR/metadata_smoke_deployment.yaml" "$smoke_dep"
render "$MANIFEST_DIR/plain_client_deployment.yaml" "$plain_dep"
probs="$(check_runner_deployment "$dep")"
if [ -z "$probs" ]; then
  pass "runner Deployment $RUNNER_NAME renders correctly: namespace $K8S_NAMESPACE, serviceAccount $K8S_SA, replicas 1, idle (sleep infinity), regional_endpoint, GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=$ENABLE_RUNTIME_BOUND_TOKEN, no API key"
  pass "Agent Registry label $AGENT_REGISTRY_LABEL=AGENT present"
else
  while IFS= read -r l; do [ -n "$l" ] && fail "runner Deployment: $l"; done <<< "$probs"
fi
if [ "$IDENTITY_MODE" = agent ]; then
  probs="$(check_agent_identity_annotations "$dep" pod_template)"
  if [ -z "$probs" ]; then
    if [ "$ENABLE_RUNTIME_BOUND_TOKEN" = true ]; then
      pass "identity_mode=agent (EXPERIMENTAL): runner pod template has Agent Identity annotations ($(expected_agent_identity), inject-podcertificates=true [Path A bound-token])"
    else
      pass "identity_mode=agent (EXPERIMENTAL): runner pod template has Agent Identity annotations ($(expected_agent_identity), inject-podcertificates omitted [Path B unbound-token])"
    fi
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "runner Agent Identity: $l"; done <<< "$probs"
  fi
else
  if grep -qE "iam\.gke\.io/(spiffe-identity-type|identity|inject-podcertificates)" "$dep"; then
    fail "identity_mode=workload: runner pod template must not carry experimental Agent Identity annotations"
  else
    pass "identity_mode=workload: standard GKE Workload Identity / ADC (no experimental iam.gke.io Agent Identity annotations)"
  fi
fi
if grep -qF "$ISTIO_SIDECAR_EXCL_ANN" "$dep" "$smoke_dep" "$plain_dep"; then
  fail "dead Istio sidecar annotation $ISTIO_SIDECAR_EXCL_ANN found in rendered ambient workload manifest(s)"
else
  pass "no dead Istio sidecar annotation ($ISTIO_SIDECAR_EXCL_ANN) in ambient workload manifests"
fi
if [ "${K8S_OK:-no}" = yes ]; then
  if kubectl apply --dry-run=server -f "$dep" >/dev/null 2>&1; then
    pass "server-side dry-run: runner Deployment is admissible in ambient namespace $K8S_NAMESPACE"
  else fail "server-side dry-run of the runner Deployment failed in $K8S_NAMESPACE"; fi
  if kubectl get deployment "$RUNNER_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1; then
    live_istio="$(kubectl get deployment "$RUNNER_NAME" -n "$K8S_NAMESPACE" \
      -o "jsonpath={.spec.template.metadata.annotations.traffic\.sidecar\.istio\.io/excludeOutboundIPRanges}" 2>/dev/null || true)"
    if [ -n "$live_istio" ]; then
      warn "live Deployment $RUNNER_NAME is stale: still carries dead Istio annotation $ISTIO_SIDECAR_EXCL_ANN (run_governed.sh reconciles it automatically from the current manifest)"
    else
      pass "live Deployment $RUNNER_NAME has no dead Istio annotation"
    fi
    avail="$(kubectl get deployment "$RUNNER_NAME" -n "$K8S_NAMESPACE" -o 'jsonpath={.status.availableReplicas}' 2>/dev/null || true)"
    if [ "${avail:-0}" -ge 1 ] 2>/dev/null; then pass "runner Deployment $RUNNER_NAME is Ready ($avail available)"
    else fail "runner Deployment $RUNNER_NAME exists but is not Ready (kubectl describe deploy $RUNNER_NAME -n $K8S_NAMESPACE)"; fi
  else
    warn "runner Deployment not created yet (run_governed.sh applies it and waits for Ready)"
  fi
fi
rm -f "$dep" "$smoke_dep" "$plain_dep"
iam_policy_json="$(gcloud projects get-iam-policy "$PROJECT_ID" --format=json 2>/dev/null || true)"
if printf '%s' "$iam_policy_json" | grep -qF "$(wi_principal)"; then
  pass "Workload Identity principal has an IAM binding (roles/aiplatform.user expected)"
else fail "no IAM binding for $(wi_principal)"; fi
if printf '%s' "$iam_policy_json" | grep -qF "$(agent_identity_principal)"; then
  pass "Agent Identity principal has an IAM binding ($(agent_identity_principal))"
else fail "no IAM binding for Agent Identity principal $(agent_identity_principal)"; fi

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
swp_file="$BUILD_DIR/verify-swp-gateway.json"
rm -f "$pol_file" "$rule_file" "$swp_file"
if swp_policy_export "$pol_file"; then
  pass "SWP policy $SWP_POLICY_NAME exists (export)"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" policy "$pol_file" --project "$PROJECT_ID" \
      --region "$REGION" --name "$SWP_POLICY_NAME" \
      --tls-inspection-policy "$TLS_INSPECTION_POLICY_NAME" --project-number "$PROJECT_NUMBER")"; then
    pass "SWP policy name/location/tlsInspectionPolicy = $SWP_POLICY_NAME -> $TLS_INSPECTION_POLICY_NAME"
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
  pass "SWP infra-only rule allow-gemini exists (export)"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" rule "$rule_file" --project "$PROJECT_ID" \
      --region "$REGION" --policy "$SWP_POLICY_NAME" --name allow-gemini \
      --host "$(vertex_endpoint_host)")"; then
    pass "SWP infra-only rule allow-gemini: ALLOW, enabled, host() == '$(vertex_endpoint_host)' (Agent Gateway traffic is governed by AuthzPolicy below)"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "SWP rule allow-gemini: $l"; done <<< "$probs"
  fi
else
  fail "SWP rule allow-gemini not found in policy $SWP_POLICY_NAME"
fi
if gcloud network-services gateways describe "$SWP_NAME" --location="$REGION" \
    --project="$PROJECT_ID" --format=json > "$swp_file" 2>/dev/null; then
  if probs="$(swp_gateway_check "$swp_file")"; then
    pass "SWP $SWP_NAME: SECURE_WEB_GATEWAY, EXPLICIT_ROUTING_MODE, ports include 443 and 80, certificateUrls=$SWP_CERT_NAME, serverTlsPolicy=$SERVER_TLS_POLICY_NAME, subnetwork=$SUBNET"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "SWP $SWP_NAME: $l"; done <<< "$probs"
  fi
else
  fail "SWP $SWP_NAME not found in $REGION"
fi

log "Self-managed Agent Gateway & AuthzPolicy"
gw_json="$(gcloud beta network-services agent-gateways describe "$GATEWAY_NAME" \
  --location="$REGION" --project="$PROJECT_ID" --format=json 2>/dev/null || true)"
if [ -z "$gw_json" ]; then
  fail "Agent Gateway $GATEWAY_NAME not found in $REGION"
else
  pass "Agent Gateway $GATEWAY_NAME exists in $REGION"
  if printf '%s' "$gw_json" | grep -q '"selfManaged"'; then pass "gateway is selfManaged"
  else fail "gateway is not selfManaged (token policies require selfManaged)"; fi
  printf '%s' "$gw_json" > "$BUILD_DIR/verify-agent-gateway.json"
  if probs="$(gateway_backed_by_swp "$BUILD_DIR/verify-agent-gateway.json")"; then
    pass "gateway references $SWP_NAME (${probs#OK })"
  else fail "gateway: $probs"; fi
fi

ap_file="$BUILD_DIR/verify-authz-policy.json"
if authz_policy_describe > "$ap_file" 2>/dev/null; then
  pass "Agent Gateway AuthzPolicy $AUTHZ_POLICY_NAME exists in $REGION"
  if probs="$("$LAB_PYTHON" "$INFRA_DIR/swp_check.py" authz-policy "$ap_file" \
      --project "$PROJECT_ID" --region "$REGION" --name "$AUTHZ_POLICY_NAME" \
      --gateway "$GATEWAY_NAME" --sni "$(vertex_endpoint_host)" \
      --project-number "$PROJECT_NUMBER")"; then
    pass "AuthzPolicy $AUTHZ_POLICY_NAME targets agentGateways/$GATEWAY_NAME and ALLOWs SNI '$(vertex_endpoint_host)'"
  else
    while IFS= read -r l; do [ -n "$l" ] && fail "AuthzPolicy $AUTHZ_POLICY_NAME: $l"; done <<< "$probs"
  fi
else
  fail "Agent Gateway AuthzPolicy $AUTHZ_POLICY_NAME not found in $REGION"
fi

if [ "${VERIFY_METADATA_BYPASS:-no}" = yes ] && [ "${K8S_OK:-no}" = yes ]; then
  if "$INFRA_DIR/repro_metadata_interception.sh" >/dev/null; then
    pass "Ambient metadata bypass check: 169.254.169.254 bypassed governed egress"
  else
    fail "Ambient metadata bypass is broken; GKE metadata traffic is being intercepted by governed egress."
  fi
else
  warn "Ambient metadata bypass check not run (VERIFY_METADATA_BYPASS=yes or ./repro_metadata_interception.sh)"
fi

if [ "${VERIFY_SWP_CONNECTIVITY:-no}" = yes ] && [ "${K8S_OK:-no}" = yes ]; then
  if "$INFRA_DIR/check_swp_connectivity.sh" >/dev/null; then
    pass "Ambient -> SWP live HTTPS connectivity check: plain-client reached $(vertex_endpoint_host) over TLS"
  else fail "Ambient -> SWP live HTTPS connectivity check FAILED (run check_swp_connectivity.sh for details)"; fi
else
  warn "Ambient -> SWP live connectivity check not run (creates a temporary plain-client Deployment; VERIFY_SWP_CONNECTIVITY=yes or ./check_swp_connectivity.sh)"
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
