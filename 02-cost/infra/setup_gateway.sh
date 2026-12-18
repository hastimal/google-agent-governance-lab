#!/usr/bin/env bash
# Provision the 02-cost Agent Gateway infrastructure, in dependency order:
#   1 APIs -> 2 VPC/subnets -> 3 GKE -> 4 SWP policy/rule -> 5 SWP gateway
#   -> 6 self-managed Agent Gateway -> 7 TokenAggregationPolicy -> 8 TokenBudgetPolicy
#   -> 9 K8s namespace/SA -> print .env values
# Idempotent: existing resources are detected and skipped. Creates billable resources.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
trap 'on_error $LINENO' ERR

log "0. Preflight"
require_tools gcloud kubectl envsubst sed
require_config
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

log "3. GKE Autopilot cluster"
if exists container clusters describe "$CLUSTER_NAME" --region="$REGION"; then
  skip "cluster $CLUSTER_NAME"
else
  gcloud container clusters create-auto "$CLUSTER_NAME" --region="$REGION" \
    --network="$NETWORK" --subnetwork="$SUBNET" --labels=lab=cost-lab --project="$PROJECT_ID"
  record_created "cluster:$CLUSTER_NAME"; ok "cluster $CLUSTER_NAME"
fi
gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" --project="$PROJECT_ID"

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
render "$MANIFEST_DIR/agent_gateway.yaml" "$BUILD_DIR/agent_gateway.yaml"
if exists beta network-services agent-gateways describe "$GATEWAY_NAME" --location="$REGION"; then
  if gcloud beta network-services agent-gateways describe "$GATEWAY_NAME" --location="$REGION" \
      --project="$PROJECT_ID" --format=json | grep -q '"googleManaged"'; then
    die "Agent Gateway $GATEWAY_NAME exists but is googleManaged; token policies need a \
selfManaged gateway. Use a different GATEWAY_NAME or delete it first."
  fi
  skip "Agent Gateway $GATEWAY_NAME"
else
  gcloud beta network-services agent-gateways import "$GATEWAY_NAME" \
    --source="$BUILD_DIR/agent_gateway.yaml" --location="$REGION" --project="$PROJECT_ID"
  record_created "agent-gateway:$GATEWAY_NAME"; ok "Agent Gateway $GATEWAY_NAME (selfManaged)"
fi

log "7. TokenAggregationPolicy (must exist before the budget policy)"
render_policy "$POLICY_DIR/token_aggregation_policy.yaml" "$BUILD_DIR/token_aggregation_policy.yaml"
agg_existed=no
exists alpha network-security token-aggregation-policies describe "$AGG_POLICY_NAME" \
  --location="$REGION" && agg_existed=yes
# Import is an upsert: re-running re-applies the repo's policy (source of truth).
gcloud alpha network-security token-aggregation-policies import "$AGG_POLICY_NAME" \
  --source="$BUILD_DIR/token_aggregation_policy.yaml" --location="$REGION" --project="$PROJECT_ID"
[ "$agg_existed" = yes ] || record_created "token-aggregation-policy:$AGG_POLICY_NAME"
ok "TokenAggregationPolicy $AGG_POLICY_NAME"

log "8. TokenBudgetPolicy (HOURLY pools, dryRun: false)"
render_policy "$POLICY_DIR/token_budget_policy.yaml" "$BUILD_DIR/token_budget_policy.yaml"
bud_existed=no
exists alpha network-security token-budget-policies describe "$BUDGET_POLICY_NAME" \
  --location="$REGION" && bud_existed=yes
gcloud alpha network-security token-budget-policies import "$BUDGET_POLICY_NAME" \
  --source="$BUILD_DIR/token_budget_policy.yaml" --location="$REGION" --project="$PROJECT_ID"
[ "$bud_existed" = yes ] || record_created "token-budget-policy:$BUDGET_POLICY_NAME"
ok "TokenBudgetPolicy $BUDGET_POLICY_NAME"

log "9. Kubernetes namespace + service account"
render "$MANIFEST_DIR/k8s_agent.yaml" "$BUILD_DIR/k8s_agent.yaml"
kubectl apply -f "$BUILD_DIR/k8s_agent.yaml"
ok "namespace $K8S_NAMESPACE / serviceaccount $K8S_SA"

log "Done. Next steps"
cat <<EOF
  1. Run: 02-cost/infra/verify_gateway.sh
  2. Wire agent egress through the gateway (see infra/README.md "GKE egress wiring").
  3. Add to .env:
       COST_LAB_GATEWAY_MODE=regional_endpoint
       COST_LAB_GATEWAY_REGION=$REGION
  Created-by-lab resources are tracked in: ${STATE_FILE#"$MODULE_DIR"/}
EOF
