#!/usr/bin/env bash
# Create and prepare the COMPLETE governed 02-cost environment from scratch, in order:
#   1 APIs -> 2 VPC/subnets -> 3 GKE cluster (create / validate / optionally recreate)
#   -> 4 Workload Identity Pool shared CA -> 5 SWP mTLS prerequisites (CA pool, Root CA,
#      Certificate Manager SWP cert, TrustConfig, ServerTlsPolicy, TlsInspectionPolicy)
#   -> 6 SWP policy/rule -> 7 SWP gateway (ports [443, 80] + certificateUrls + serverTlsPolicy;
#      auto-replaces an existing SWP whose immutable ports lack 80)
#   -> 8 self-managed Agent Gateway (optionally replace) -> 9 Agent Gateway L4 AuthzPolicy
#   -> 10-11 TokenAggregationPolicy / TokenBudgetPolicy -> 12 ambient namespace/SA
#   -> 13 GCPBackend -> 14 GCPEgressPolicy -> 15 Workload Identity + Agent Identity IAM
# Idempotent: existing compatible resources are skipped; incompatible SWP TLS/ports are updated.
#
# One-command setup:
#   ASSUME_YES=yes RECREATE_CLUSTER=yes REPLACE_WRONG_GATEWAY=yes ./setup_gateway.sh
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
trap 'on_error $LINENO' ERR

log "0. Preflight"
require_tools gcloud kubectl envsubst sed openssl
"$LAB_PYTHON" -c "import yaml" 2>/dev/null \
  || die "$LAB_PYTHON lacks PyYAML (needed for token/TLS policies); use the repo .venv or pip install pyyaml"
require_config
validate_gateway_protocols      # before ANY gcloud mutation
validate_enforcement_mode
validate_runtime_bound_token_mode
validate_identity_mode
[ "$ENFORCEMENT_MODE" = lab ] && lab_mode_banner
[ "$IDENTITY_MODE" = agent ] && agent_identity_mode_banner
resolve_project_number          # Agent Identity & ServerTlsPolicy TrustConfig need project number
ok "Agent Identity: $(expected_agent_identity)"
ok "Vertex AI governed SNI: $(vertex_endpoint_host) (GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=$ENABLE_RUNTIME_BOUND_TOKEN)"
print_config
if [ "${ASSUME_YES:-}" != "yes" ]; then
  printf 'This creates billable resources (GKE, Secure Web Proxy, Private CA DevOps). Continue? [y/N] '
  read -r reply
  case "$reply" in y|Y|yes) ;; *) die "aborted";; esac
fi
rm -rf "$BUILD_DIR"; mkdir -p "$BUILD_DIR"

log "1. Enable APIs"
# shellcheck disable=SC2086
gcloud services enable $REQUIRED_APIS --project="$PROJECT_ID"
ok "APIs enabled"

log "2. VPC network and subnets"
if exists compute networks describe "$NETWORK"; then skip "network $NETWORK"; else
  gcloud compute networks create "$NETWORK" --subnet-mode=custom --project="$PROJECT_ID"
  record_created "network:$NETWORK"; ok "network $NETWORK"
fi
if exists compute networks subnets describe "$SUBNET" --region="$REGION"; then skip "subnet $SUBNET"; else
  gcloud compute networks subnets create "$SUBNET" --network="$NETWORK" --region="$REGION" \
    --range="$SUBNET_RANGE" --enable-private-ip-google-access --project="$PROJECT_ID"
  record_created "subnet:$SUBNET"; ok "subnet $SUBNET"
fi
if exists compute networks subnets describe "$PROXY_SUBNET" --region="$REGION"; then
  skip "proxy-only subnet $PROXY_SUBNET"
else
  gcloud compute networks subnets create "$PROXY_SUBNET" --network="$NETWORK" --region="$REGION" \
    --purpose=REGIONAL_MANAGED_PROXY --role=ACTIVE --range="$PROXY_SUBNET_RANGE" \
    --project="$PROJECT_ID"
  record_created "subnet:$PROXY_SUBNET"; ok "proxy-only subnet $PROXY_SUBNET"
fi

log "3. GKE cluster (Standard, 1 x ${MACHINE_TYPE} in ${NODE_ZONE}, Rapid, ambient)"
if exists container clusters describe "$CLUSTER_NAME" --region="$REGION"; then
  problems="$(cluster_problems)"
  if [ -z "$problems" ]; then
    skip "cluster $CLUSTER_NAME (compatible)"
  else
    warn "cluster $CLUSTER_NAME is incompatible with the governed lab:"
    printf '%s\n' "$problems" | sed 's/^/      - /' >&2
    [ "${RECREATE_CLUSTER:-}" = yes ] || die "refusing to modify an existing cluster. \
Re-run with RECREATE_CLUSTER=yes to DELETE and recreate $CLUSTER_NAME (all workloads in it are lost)."
    warn "RECREATE_CLUSTER=yes: cleaning up Ambient egress policies before deleting $CLUSTER_NAME to prevent orphaned Traffic Director EgressRouting resources"
    cleanup_egress_before_cluster_delete
    warn "RECREATE_CLUSTER=yes: deleting $CLUSTER_NAME in $REGION and waiting for deletion"
    delete_cluster_and_wait
    forget_k8s_state
    ok "deleted $CLUSTER_NAME"
    create_lab_cluster
    record_created "cluster:$CLUSTER_NAME"; ok "recreated cluster $CLUSTER_NAME"
  fi
else
  create_lab_cluster
  record_created "cluster:$CLUSTER_NAME"; ok "cluster $CLUSTER_NAME"
fi
gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" --project="$PROJECT_ID"
problems="$(cluster_problems)"
if [ -n "$problems" ]; then
  printf '%s\n' "$problems" | sed 's/^/      - /' >&2
  die "cluster $CLUSTER_NAME is still incompatible after create (Rapid default below \
$MIN_GKE_VERSION? set CLUSTER_VERSION=..., or check that ambient networking is available)"
fi
ok "cluster compatible: version >= $MIN_GKE_VERSION, $RELEASE_CHANNEL, Dataplane V2, Workload Identity, ambient"

log "4. Workload Identity Pool shared CA (${PROJECT_ID}.svc.id.goog)"
ensure_wi_pool_shared_ca

log "5. SWP frontend mTLS & TLS inspection prerequisites (Private CA, Cert Manager, TrustConfig, ServerTlsPolicy)"
# 5a. Private CA pool (devops tier) + Root CA
if exists privateca pools describe "$SWP_CA_POOL" --location="$REGION"; then
  skip "Private CA pool $SWP_CA_POOL"
else
  gcloud privateca pools create "$SWP_CA_POOL" --location="$REGION" --tier=devops \
    --project="$PROJECT_ID"
  record_created "ca-pool:$SWP_CA_POOL"; ok "Private CA pool $SWP_CA_POOL"
fi
if exists privateca roots describe "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" --location="$REGION"; then
  ca_state="$(gcloud privateca roots describe "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" \
    --location="$REGION" --project="$PROJECT_ID" --format='value(state)' 2>/dev/null || true)"
  if [ "$ca_state" = STAGED ] || [ "$ca_state" = DISABLED ]; then
    gcloud privateca roots enable "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" --location="$REGION" \
      --project="$PROJECT_ID" --quiet
    ok "enabled Private CA root $SWP_ROOT_CA"
  else
    skip "Private CA root $SWP_ROOT_CA ($ca_state)"
  fi
else
  gcloud privateca roots create "$SWP_ROOT_CA" --pool="$SWP_CA_POOL" --location="$REGION" \
    --subject="CN=cost-lab-swp-root, O=Google Agent Governance Lab" --auto-enable \
    --project="$PROJECT_ID" --quiet
  record_created "ca-root:$SWP_ROOT_CA"; ok "Private CA root $SWP_ROOT_CA"
fi
# Grant Network Security service agent certificateRequester on the CA pool
gcloud beta services identity create --service=networksecurity.googleapis.com \
  --project="$PROJECT_ID" >/dev/null 2>&1 || true
NS_SA="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-networksecurity.iam.gserviceaccount.com"
gcloud privateca pools add-iam-policy-binding "$SWP_CA_POOL" --location="$REGION" \
  --member="$NS_SA" --role="roles/privateca.certificateRequester" \
  --project="$PROJECT_ID" >/dev/null
ok "roles/privateca.certificateRequester -> $NS_SA on $SWP_CA_POOL"

# 5b. Certificate Manager server certificate for SWP (ephemeral key in git-ignored .build/, deleted immediately)
if exists certificate-manager certificates describe "$SWP_CERT_NAME" --location="$REGION"; then
  skip "Certificate Manager certificate $SWP_CERT_NAME"
else
  swp_key="$BUILD_DIR/swp-ephemeral.key"
  swp_crt="$BUILD_DIR/swp-ephemeral.crt"
  openssl req -x509 -newkey rsa:2048 -nodes -keyout "$swp_key" -out "$swp_crt" -days 365 \
    -subj "/CN=${SWP_NAME}.${REGION}.internal" \
    -addext "subjectAltName=DNS:${SWP_NAME}.${REGION}.internal,IP:${SWP_ADDRESS}" >/dev/null 2>&1
  gcloud certificate-manager certificates create "$SWP_CERT_NAME" --location="$REGION" \
    --certificate-file="$swp_crt" --private-key-file="$swp_key" --project="$PROJECT_ID"
  rm -f "$swp_key" "$swp_crt"
  record_created "cm-cert:$SWP_CERT_NAME"; ok "Certificate Manager certificate $SWP_CERT_NAME"
fi

# 5c. Export CA cert(s) + build/import Certificate Manager TrustConfig
ca_pem="$BUILD_DIR/swp-ca.pem"
gcloud privateca pools get-ca-certs "$SWP_CA_POOL" --location="$REGION" \
  --output-file="$ca_pem" --project="$PROJECT_ID"
spiffe_pem="$BUILD_DIR/spiffe-trust.pem"
trust_yaml="$BUILD_DIR/trust_config.yaml"
if extract_cluster_spiffe_trust_bundle "$spiffe_pem"; then
  build_trust_config_yaml "$ca_pem" "$spiffe_pem" "$trust_yaml"
else
  build_trust_config_yaml "$ca_pem" "$trust_yaml"
fi
rm -f "$ca_pem" "$spiffe_pem"
tc_existed=no
exists certificate-manager trust-configs describe "$TRUST_CONFIG_NAME" --location="$REGION" \
  && tc_existed=yes
gcloud certificate-manager trust-configs import "$TRUST_CONFIG_NAME" \
  --source="$trust_yaml" --location="$REGION" --project="$PROJECT_ID" --quiet
rm -f "$trust_yaml"
[ "$tc_existed" = yes ] || record_created "trust-config:$TRUST_CONFIG_NAME"
ok "Certificate Manager TrustConfig $TRUST_CONFIG_NAME"

# 5d. Network Security ServerTlsPolicy (ALLOW_INVALID_OR_MISSING_CLIENT_CERT + TrustConfig)
render "$MANIFEST_DIR/server_tls_policy.yaml" "$BUILD_DIR/server_tls_policy.yaml"
stp_existed=no
exists network-security server-tls-policies describe "$SERVER_TLS_POLICY_NAME" --location="$REGION" \
  && stp_existed=yes
gcloud network-security server-tls-policies import "$SERVER_TLS_POLICY_NAME" \
  --source="$BUILD_DIR/server_tls_policy.yaml" --location="$REGION" --project="$PROJECT_ID" --quiet
[ "$stp_existed" = yes ] || record_created "server-tls-policy:$SERVER_TLS_POLICY_NAME"
ok "ServerTlsPolicy $SERVER_TLS_POLICY_NAME (ALLOW_INVALID_OR_MISSING_CLIENT_CERT)"

# 5e. Network Security TlsInspectionPolicy (installed gcloud has import/export/list/delete; no describe)
render "$MANIFEST_DIR/tls_inspection_policy.yaml" "$BUILD_DIR/tls_inspection_policy.yaml"
tip_existed=no
gcloud network-security tls-inspection-policies list --location="$REGION" --project="$PROJECT_ID" \
  --format='value(name)' 2>/dev/null | grep -q "/tlsInspectionPolicies/${TLS_INSPECTION_POLICY_NAME}$" \
  && tip_existed=yes
gcloud network-security tls-inspection-policies import "$TLS_INSPECTION_POLICY_NAME" \
  --source="$BUILD_DIR/tls_inspection_policy.yaml" --location="$REGION" \
  --project="$PROJECT_ID" --quiet
[ "$tip_existed" = yes ] || record_created "tls-inspection-policy:$TLS_INSPECTION_POLICY_NAME"
ok "TlsInspectionPolicy $TLS_INSPECTION_POLICY_NAME -> caPools/$SWP_CA_POOL"

log "6. Secure Web Proxy GatewaySecurityPolicy (TLS inspection transport layer)"
render "$MANIFEST_DIR/swp_policy.yaml" "$BUILD_DIR/swp_policy.yaml"
render "$MANIFEST_DIR/swp_rule_allow_gemini.yaml" "$BUILD_DIR/swp_rule.yaml"
pol_existed=no
swp_policy_exists && pol_existed=yes
# Import is an upsert so an existing policy without tlsInspectionPolicy is upgraded in place.
gcloud network-security gateway-security-policies import "$SWP_POLICY_NAME" \
  --source="$BUILD_DIR/swp_policy.yaml" --location="$REGION" --project="$PROJECT_ID" --quiet
[ "$pol_existed" = yes ] || record_created "swp-policy:$SWP_POLICY_NAME"
ok "SWP policy $SWP_POLICY_NAME (tlsInspectionPolicy=$TLS_INSPECTION_POLICY_NAME)"
# Retained only for standalone SWP infrastructure diagnostics (NOT Agent Gateway governance).
gcloud network-security gateway-security-policies rules import allow-gemini \
  --gateway-security-policy="$SWP_POLICY_NAME" --source="$BUILD_DIR/swp_rule.yaml" \
  --location="$REGION" --project="$PROJECT_ID" --quiet
ok "SWP infra-only rule allow-gemini (host == $(vertex_endpoint_host); Agent Gateway governance uses AuthzPolicy below)"

log "7. Secure Web Proxy gateway (ports [443, 80] + certificateUrls + serverTlsPolicy)"
render "$MANIFEST_DIR/swp_gateway.yaml" "$BUILD_DIR/swp_gateway.yaml"
import_swp() {
  gcloud network-services gateways import "$SWP_NAME" --source="$BUILD_DIR/swp_gateway.yaml" \
    --location="$REGION" --project="$PROJECT_ID" --quiet
}
if exists network-services gateways describe "$SWP_NAME" --location="$REGION"; then
  gcloud network-services gateways describe "$SWP_NAME" --location="$REGION" \
    --project="$PROJECT_ID" --format=json > "$BUILD_DIR/swp_current.json"
  if swp_probs="$(swp_gateway_check "$BUILD_DIR/swp_current.json")"; then
    skip "SWP $SWP_NAME (frontend mTLS + ports [443, 80] configured)"
  else
    warn "existing SWP $SWP_NAME is missing required mTLS/port fields:"
    printf '%s\n' "$swp_probs" | sed 's/^/      - /' >&2
    if printf '%s\n' "$swp_probs" | grep -q "missing required port"; then
      # SWP `ports` is immutable once created; if an older lab run created SWP with [443] only,
      # detach dependent Agent Gateway if present, replace SWP with [443, 80] + mTLS, and step 8
      # will re-create the Agent Gateway immediately.
      warn "SWP ports are immutable on existing gateways; replacing $SWP_NAME so ports [443, 80] + mTLS take effect"
      if exists beta network-services agent-gateways describe "$GATEWAY_NAME" --location="$REGION"; then
        if authz_policy_exists; then
          gcloud beta network-security authz-policies delete "$AUTHZ_POLICY_NAME" \
            --location="$REGION" --project="$PROJECT_ID" --quiet
        fi
        for pol in token-budget-policies:"$BUDGET_POLICY_NAME" \
                   token-aggregation-policies:"$AGG_POLICY_NAME"; do
          if exists alpha network-security "${pol%%:*}" describe "${pol#*:}" --location="$REGION"; then
            gcloud alpha network-security "${pol%%:*}" delete "${pol#*:}" --location="$REGION" \
              --project="$PROJECT_ID" --quiet
          fi
        done
        gcloud beta network-services agent-gateways delete "$GATEWAY_NAME" --location="$REGION" \
          --project="$PROJECT_ID" --quiet
        ok "temporarily detached Agent Gateway $GATEWAY_NAME before SWP port replacement (re-created in step 8)"
      fi
      gcloud network-services gateways delete "$SWP_NAME" --location="$REGION" \
        --project="$PROJECT_ID" --quiet
      import_swp
      record_created "swp:$SWP_NAME"
      ok "recreated SWP $SWP_NAME (ports [443, 80], certificateUrls, serverTlsPolicy)"
    else
      import_swp
      ok "updated SWP $SWP_NAME (certificateUrls, serverTlsPolicy)"
    fi
  fi
else
  import_swp
  record_created "swp:$SWP_NAME"; ok "SWP $SWP_NAME (ports [443, 80], certificateUrls, serverTlsPolicy)"
fi

log "8. Self-managed Agent Gateway"
render_protocols
render "$MANIFEST_DIR/agent_gateway.yaml" "$BUILD_DIR/agent_gateway.yaml"
import_gateway() {
  gcloud beta network-services agent-gateways import "$GATEWAY_NAME" \
    --source="$BUILD_DIR/agent_gateway.yaml" --location="$REGION" --project="$PROJECT_ID"
  record_created "agent-gateway:$GATEWAY_NAME"; ok "Agent Gateway $GATEWAY_NAME (selfManaged -> $SWP_NAME)"
}
if exists beta network-services agent-gateways describe "$GATEWAY_NAME" --location="$REGION"; then
  gw_json="$(gcloud beta network-services agent-gateways describe "$GATEWAY_NAME" \
    --location="$REGION" --project="$PROJECT_ID" --format=json)"
  gw_problem=""
  if printf '%s' "$gw_json" | grep -q '"googleManaged"'; then
    gw_problem="it is googleManaged (token policies need selfManaged)"
  elif ! { printf '%s' "$gw_json" > "$BUILD_DIR/agent_gateway_current.json" \
           && gateway_backed_by_swp "$BUILD_DIR/agent_gateway_current.json" >/dev/null; }; then
    gw_problem="it is not backed by Secure Web Proxy $SWP_NAME"
  fi
  if [ -z "$gw_problem" ]; then
    skip "Agent Gateway $GATEWAY_NAME (selfManaged -> $SWP_NAME)"
  else
    [ "${REPLACE_WRONG_GATEWAY:-}" = yes ] || die "Agent Gateway $GATEWAY_NAME exists but \
$gw_problem. Re-run with REPLACE_WRONG_GATEWAY=yes to delete and recreate it, or use another GATEWAY_NAME."
    warn "REPLACE_WRONG_GATEWAY=yes: $GATEWAY_NAME $gw_problem; replacing it"
    if authz_policy_exists; then
      gcloud beta network-security authz-policies delete "$AUTHZ_POLICY_NAME" \
        --location="$REGION" --project="$PROJECT_ID" --quiet
      ok "deleted authz-policies/$AUTHZ_POLICY_NAME (re-imported below)"
    fi
    for pol in token-budget-policies:"$BUDGET_POLICY_NAME" \
               token-aggregation-policies:"$AGG_POLICY_NAME"; do
      if exists alpha network-security "${pol%%:*}" describe "${pol#*:}" --location="$REGION"; then
        gcloud alpha network-security "${pol%%:*}" delete "${pol#*:}" --location="$REGION" \
          --project="$PROJECT_ID" --quiet
        ok "deleted ${pol%%:*}/${pol#*:} (re-imported below)"
      fi
    done
    gcloud beta network-services agent-gateways delete "$GATEWAY_NAME" --location="$REGION" \
      --project="$PROJECT_ID" --quiet
    ok "deleted incompatible Agent Gateway $GATEWAY_NAME"
    import_gateway
  fi
else
  import_gateway
fi

log "9. Agent Gateway L4 AuthzPolicy (attached to agentGateways/$GATEWAY_NAME)"
render "$MANIFEST_DIR/agent_gateway_authz_policy.yaml" "$BUILD_DIR/agent_gateway_authz_policy.yaml"
ap_existed=no
authz_policy_exists && ap_existed=yes
authz_policy_import "$BUILD_DIR/agent_gateway_authz_policy.yaml"
[ "$ap_existed" = yes ] || record_created "authz-policy:$AUTHZ_POLICY_NAME"
ok "AuthzPolicy $AUTHZ_POLICY_NAME -> agentGateways/$GATEWAY_NAME (ALLOW SNI $(vertex_endpoint_host))"

log "10-11. Token management policies (enforcement mode: $ENFORCEMENT_MODE)"
setup_token_policies

log "12. Kubernetes namespace (ambient) + service account"
render "$MANIFEST_DIR/k8s_agent.yaml" "$BUILD_DIR/k8s_agent.yaml"
ns_existed=no
kubectl get namespace "$K8S_NAMESPACE" >/dev/null 2>&1 && ns_existed=yes
kubectl apply -f "$BUILD_DIR/k8s_agent.yaml"
kubectl label namespace "$K8S_NAMESPACE" "${AMBIENT_LABEL}=ambient" --overwrite
[ "$ns_existed" = yes ] || record_created "k8s-namespace:$K8S_NAMESPACE"
ok "namespace $K8S_NAMESPACE (${AMBIENT_LABEL}=ambient) / serviceaccount $K8S_SA"

log "13. Ambient egress: GCPBackend -> Secure Web Proxy"
check_ambient_crds
exists network-services gateways describe "$SWP_NAME" --location="$REGION" \
  || die "Secure Web Proxy $SWP_NAME not found; cannot create GCPBackend"
render "$MANIFEST_DIR/swp_backend.yaml" "$BUILD_DIR/swp_backend.yaml"
be_existed=no
kubectl get gcpbackend "$SWP_BACKEND_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1 && be_existed=yes
kubectl apply -f "$BUILD_DIR/swp_backend.yaml"
[ "$be_existed" = yes ] || record_created "k8s-gcpbackend:$SWP_BACKEND_NAME"
ok "GCPBackend $SWP_BACKEND_NAME -> $(swp_service_uri)"

log "14. Ambient egress: GCPEgressPolicy (internal CIDRs excluded)"
build_exclude_cidrs
ok "excluded from proxy: $EXCLUDE_CIDRS"
render "$MANIFEST_DIR/egress_policy.yaml" "$BUILD_DIR/egress_policy.yaml"
eg_existed=no
kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1 \
  && eg_existed=yes
kubectl apply -f "$BUILD_DIR/egress_policy.yaml"
[ "$eg_existed" = yes ] || record_created "k8s-gcpegresspolicy:$EGRESS_POLICY_NAME"
ok "GCPEgressPolicy $EGRESS_POLICY_NAME -> GCPBackend/$SWP_BACKEND_NAME"

log "15. IAM: let ${K8S_NAMESPACE}/${K8S_SA} call Gemini (Workload Identity + Agent Identity principals)"
iam_json="$(gcloud projects get-iam-policy "$PROJECT_ID" --format=json)"
WI_MEMBER="$(wi_principal)"
if printf '%s' "$iam_json" | grep -qF "$WI_MEMBER"; then
  skip "IAM binding for $WI_MEMBER"
else
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="$WI_MEMBER" \
    --role=roles/aiplatform.user --condition=None >/dev/null
  record_created "iam-binding:roles/aiplatform.user"
  ok "roles/aiplatform.user -> $WI_MEMBER"
fi
AI_MEMBER="$(agent_identity_principal)"
if printf '%s' "$iam_json" | grep -qF "$AI_MEMBER"; then
  skip "IAM binding for Agent Identity $AI_MEMBER"
else
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="$AI_MEMBER" \
    --role=roles/aiplatform.user --condition=None >/dev/null
  record_created "iam-binding-agent-identity:roles/aiplatform.user"
  ok "roles/aiplatform.user -> $AI_MEMBER"
fi

log "Done. Next steps"
cat <<EOF
  Chain: GKE agent ($K8S_NAMESPACE, ambient) -> GCPEgressPolicy -> GCPBackend
         -> SWP $SWP_NAME (frontend mTLS: $SERVER_TLS_POLICY_NAME, ports [443, 80])
         -> Agent Gateway $GATEWAY_NAME (AuthzPolicy $AUTHZ_POLICY_NAME + token policies)
         -> $(vertex_endpoint_host)
  1. Run: 02-cost/infra/verify_gateway.sh
  2. Optional SWP connectivity smoke: 02-cost/infra/check_swp_connectivity.sh
  3. Build the image:   02-cost/infra/build_and_push.sh
  4. Validate in order: COST_LAB_ENFORCEMENT_MODE=$ENFORCEMENT_MODE 02-cost/infra/run_governed.sh normal
     (then repetitive, runaway)
  Enforcement mode: $ENFORCEMENT_MODE$( [ "$ENFORCEMENT_MODE" = lab ] && printf '\n  !!! %s' "$LAB_MODE_WARNING")
  Created-by-lab resources are tracked in: ${STATE_FILE#"$MODULE_DIR"/}
EOF
