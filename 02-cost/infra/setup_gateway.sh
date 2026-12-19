#!/usr/bin/env bash
# Create and prepare the COMPLETE governed 02-cost environment from scratch, in order:
#   1 APIs -> 2 VPC/subnets -> 3 GKE cluster (create / validate / optionally recreate)
#   -> 4 SWP policy/rule -> 5 SWP -> 6 self-managed Agent Gateway (optionally replace)
#   -> 7 TokenAggregationPolicy -> 8 TokenBudgetPolicy -> 9 ambient namespace/SA
#   -> 10 GCPBackend -> 11 GCPEgressPolicy -> 12 Workload Identity IAM
# Idempotent: existing compatible resources are skipped. Creates billable resources.
#
# One-command setup:
#   ASSUME_YES=yes RECREATE_CLUSTER=yes REPLACE_WRONG_GATEWAY=yes ./setup_gateway.sh
#   RECREATE_CLUSTER=yes       delete + recreate an INCOMPATIBLE existing CLUSTER_NAME
#   REPLACE_WRONG_GATEWAY=yes  delete + recreate an incompatible existing GATEWAY_NAME
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
trap 'on_error $LINENO' ERR

log "0. Preflight"
require_tools gcloud kubectl envsubst sed
"$LAB_PYTHON" -c "import yaml" 2>/dev/null \
  || die "$LAB_PYTHON lacks PyYAML (needed for token policies); use the repo .venv or pip install pyyaml"
require_config
validate_gateway_protocols      # before ANY gcloud mutation
print_config
if [ "${ASSUME_YES:-}" != "yes" ]; then
  printf 'This creates billable resources (GKE, Secure Web Proxy). Continue? [y/N] '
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
    --range="$PROXY_SUBNET_RANGE" --purpose=REGIONAL_MANAGED_PROXY --role=ACTIVE \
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

log "4. Secure Web Proxy policy + allow rule"
render "$MANIFEST_DIR/swp_policy.yaml" "$BUILD_DIR/swp_policy.yaml"
render "$MANIFEST_DIR/swp_rule_allow_gemini.yaml" "$BUILD_DIR/swp_rule.yaml"
if exists network-security gateway-security-policies describe "$SWP_POLICY_NAME" --location="$REGION"; then
  skip "SWP policy $SWP_POLICY_NAME"
else
  gcloud network-security gateway-security-policies import "$SWP_POLICY_NAME" \
    --source="$BUILD_DIR/swp_policy.yaml" --location="$REGION" --project="$PROJECT_ID"
  record_created "swp-policy:$SWP_POLICY_NAME"; ok "SWP policy $SWP_POLICY_NAME"
fi
# Rule import is an upsert, so it is safe to re-run.
gcloud network-security gateway-security-policies rules import allow-gemini \
  --gateway-security-policy="$SWP_POLICY_NAME" --source="$BUILD_DIR/swp_rule.yaml" \
  --location="$REGION" --project="$PROJECT_ID"
ok "SWP rule allow-gemini (host == ${REGION}-aiplatform.googleapis.com)"

log "5. Secure Web Proxy gateway"
render "$MANIFEST_DIR/swp_gateway.yaml" "$BUILD_DIR/swp_gateway.yaml"
if exists network-services gateways describe "$SWP_NAME" --location="$REGION"; then
  skip "SWP $SWP_NAME"
else
  gcloud network-services gateways import "$SWP_NAME" --source="$BUILD_DIR/swp_gateway.yaml" \
    --location="$REGION" --project="$PROJECT_ID"
  record_created "swp:$SWP_NAME"; ok "SWP $SWP_NAME"
fi

log "6. Self-managed Agent Gateway"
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
  elif ! printf '%s' "$gw_json" | grep -q "locations/${REGION}/gateways/${SWP_NAME}"; then
    gw_problem="it is not backed by Secure Web Proxy $SWP_NAME"
  fi
  if [ -z "$gw_problem" ]; then
    skip "Agent Gateway $GATEWAY_NAME (selfManaged -> $SWP_NAME)"
  else
    [ "${REPLACE_WRONG_GATEWAY:-}" = yes ] || die "Agent Gateway $GATEWAY_NAME exists but \
$gw_problem. Re-run with REPLACE_WRONG_GATEWAY=yes to delete and recreate it, or use another GATEWAY_NAME."
    warn "REPLACE_WRONG_GATEWAY=yes: $GATEWAY_NAME $gw_problem; replacing it"
    # Policies attached to the gateway must go first; steps 7-8 re-import them.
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

# apply_token_policy <kind> <name> <rendered yaml> <state-key>
# gcloud alpha import first; REST v1alpha1 fallback only on CLI-surface / "Method not found".
# Any failure stops setup with a classified error (never treated as success).
apply_token_policy() {
  local kind=$1 name=$2 src=$3 key=$4 out rc=0 fb=""
  [ "${TOKEN_POLICY_REST_FALLBACK:-yes}" = yes ] || fb="--no-rest-fallback"
  # shellcheck disable=SC2086
  out="$("$LAB_PYTHON" "$INFRA_DIR/token_policy.py" apply --kind "$kind" --name "$name" \
    --project "$PROJECT_ID" --location "$REGION" --source "$src" $fb)" || rc=$?
  case "$rc" in
    0) ;;
    10) die "token $kind policy: gcloud CLI surface missing and REST fallback unavailable/disabled (see above)";;
    11) die "token $kind policy: method unavailable (Preview API not enabled for $PROJECT_ID?) (see above)";;
    12) die "token $kind policy: permission denied (IAM); grant networksecurity admin rights (see above)";;
    13) die "token $kind policy: schema/validation error in $src (see above)";;
    *)  die "token $kind policy: failed (exit $rc, see above)";;
  esac
  printf '%s\n' "$out" | grep -qx 'existed=yes' || record_created "$key"
  ok "token $kind policy $name ($(printf '%s\n' "$out" | sed -n 's/^applied-via=//p'))"
}

log "7. TokenAggregationPolicy (must exist before the budget policy)"
render_policy "$POLICY_DIR/token_aggregation_policy.yaml" "$BUILD_DIR/token_aggregation_policy.yaml"
apply_token_policy aggregation "$AGG_POLICY_NAME" "$BUILD_DIR/token_aggregation_policy.yaml" \
  "token-aggregation-policy:$AGG_POLICY_NAME"

log "8. TokenBudgetPolicy (HOURLY pools, dryRun: false)"
render_policy "$POLICY_DIR/token_budget_policy.yaml" "$BUILD_DIR/token_budget_policy.yaml"
apply_token_policy budget "$BUDGET_POLICY_NAME" "$BUILD_DIR/token_budget_policy.yaml" \
  "token-budget-policy:$BUDGET_POLICY_NAME"

log "9. Kubernetes namespace (ambient) + service account"
render "$MANIFEST_DIR/k8s_agent.yaml" "$BUILD_DIR/k8s_agent.yaml"
ns_existed=no
kubectl get namespace "$K8S_NAMESPACE" >/dev/null 2>&1 && ns_existed=yes
kubectl apply -f "$BUILD_DIR/k8s_agent.yaml"
# Explicit label too, in case the namespace pre-existed without it.
kubectl label namespace "$K8S_NAMESPACE" "${AMBIENT_LABEL}=ambient" --overwrite
[ "$ns_existed" = yes ] || record_created "k8s-namespace:$K8S_NAMESPACE"
ok "namespace $K8S_NAMESPACE (${AMBIENT_LABEL}=ambient) / serviceaccount $K8S_SA"

log "10. Ambient egress: GCPBackend -> Secure Web Proxy"
check_ambient_crds
# Requires the SWP from step 5 to exist.
exists network-services gateways describe "$SWP_NAME" --location="$REGION" \
  || die "Secure Web Proxy $SWP_NAME not found; cannot create GCPBackend"
render "$MANIFEST_DIR/swp_backend.yaml" "$BUILD_DIR/swp_backend.yaml"
be_existed=no
kubectl get gcpbackend "$SWP_BACKEND_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1 && be_existed=yes
kubectl apply -f "$BUILD_DIR/swp_backend.yaml"
[ "$be_existed" = yes ] || record_created "k8s-gcpbackend:$SWP_BACKEND_NAME"
ok "GCPBackend $SWP_BACKEND_NAME -> $(swp_service_uri)"

log "11. Ambient egress: GCPEgressPolicy (internal CIDRs excluded)"
build_exclude_cidrs
ok "excluded from proxy: $EXCLUDE_CIDRS"
render "$MANIFEST_DIR/egress_policy.yaml" "$BUILD_DIR/egress_policy.yaml"
eg_existed=no
kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1 \
  && eg_existed=yes
kubectl apply -f "$BUILD_DIR/egress_policy.yaml"
[ "$eg_existed" = yes ] || record_created "k8s-gcpegresspolicy:$EGRESS_POLICY_NAME"
ok "GCPEgressPolicy $EGRESS_POLICY_NAME -> GCPBackend/$SWP_BACKEND_NAME"

log "12. Workload Identity: let ${K8S_NAMESPACE}/${K8S_SA} call Gemini (roles/aiplatform.user)"
WI_MEMBER="$(wi_principal)"
if gcloud projects get-iam-policy "$PROJECT_ID" --format=json \
    | grep -qF "$WI_MEMBER"; then
  skip "IAM binding for $WI_MEMBER"
else
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="$WI_MEMBER" \
    --role=roles/aiplatform.user --condition=None >/dev/null
  record_created "iam-binding:roles/aiplatform.user"
  ok "roles/aiplatform.user -> $WI_MEMBER"
fi

log "Done. Next steps"
cat <<EOF
  Chain: GKE agent ($K8S_NAMESPACE, ambient) -> GCPEgressPolicy -> GCPBackend -> SWP $SWP_NAME
         -> Agent Gateway $GATEWAY_NAME (token policies) -> ${REGION}-aiplatform.googleapis.com
  1. Run: 02-cost/infra/verify_gateway.sh
  2. Build the image:   02-cost/infra/build_and_push.sh
  3. Validate in order: 02-cost/infra/run_governed.sh normal   (then repetitive, runaway)
  4. Follow the first governed live run checklist (02-cost/infra/README.md).
  Created-by-lab resources are tracked in: ${STATE_FILE#"$MODULE_DIR"/}
EOF
