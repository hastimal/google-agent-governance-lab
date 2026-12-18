#!/usr/bin/env bash
# Shared helpers for 02-cost/infra scripts. Sourced, not executed.
# Bash 3.2 compatible (macOS default).

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODULE_DIR="$(cd "${INFRA_DIR}/.." && pwd)"
MANIFEST_DIR="${INFRA_DIR}/manifests"
POLICY_DIR="${MODULE_DIR}/policies"
BUILD_DIR="${INFRA_DIR}/.build"          # rendered manifests (git-ignored)
STATE_FILE="${INFRA_DIR}/.state/created.txt"  # resources THIS lab created (git-ignored)

# ---- configuration (override via environment) -------------------------------------------
PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
REGION="${REGION:-us-central1}"
NETWORK="${NETWORK:-cost-lab-vpc}"
SUBNET="${SUBNET:-cost-lab-subnet}"
SUBNET_RANGE="${SUBNET_RANGE:-10.10.0.0/20}"
PROXY_SUBNET="${PROXY_SUBNET:-cost-lab-proxy-only}"
PROXY_SUBNET_RANGE="${PROXY_SUBNET_RANGE:-10.10.16.0/23}"
CLUSTER_NAME="${CLUSTER_NAME:-cost-lab-cluster}"
SWP_NAME="${SWP_NAME:-cost-lab-swp}"
SWP_POLICY_NAME="${SWP_POLICY_NAME:-cost-lab-swp-policy}"
SWP_ADDRESS="${SWP_ADDRESS:-10.10.0.100}"
GATEWAY_NAME="${GATEWAY_NAME:-cost-governance-gateway}"
AGG_POLICY_NAME="${AGG_POLICY_NAME:-cost-lab-aggregation}"
BUDGET_POLICY_NAME="${BUDGET_POLICY_NAME:-cost-lab-budget}"
K8S_NAMESPACE="${K8S_NAMESPACE:-cost-lab}"
K8S_SA="${K8S_SA:-cost-lab-agent}"
SWP_BACKEND_NAME="${SWP_BACKEND_NAME:-cost-lab-swp-backend}"
EGRESS_POLICY_NAME="${EGRESS_POLICY_NAME:-cost-lab-egress}"
EXTRA_EXCLUDE_CIDRS="${EXTRA_EXCLUDE_CIDRS:-}"   # space-separated extra internal CIDRs
AMBIENT_LABEL="networking.gke.io/dataplane-mode"

REQUIRED_APIS="compute.googleapis.com container.googleapis.com networkservices.googleapis.com \
networksecurity.googleapis.com certificatemanager.googleapis.com aiplatform.googleapis.com \
agentregistry.googleapis.com logging.googleapis.com monitoring.googleapis.com"

# ---- output -------------------------------------------------------------------------------
log()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
ok()   { printf '  \033[32m✔\033[0m %s\n' "$*"; }
skip() { printf '  \033[33m•\033[0m %s (already exists, skipping)\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

on_error() {
  local code=$? line=$1
  printf '\033[1;31mFAILED\033[0m at %s line %s (exit %s). Fix the error above and re-run;\n' \
    "$(basename "$0")" "$line" "$code" >&2
  printf 'setup is idempotent and will skip resources that already exist.\n' >&2
  exit "$code"
}

# ---- checks -------------------------------------------------------------------------------
require_tools() {
  local missing=""
  for t in "$@"; do command -v "$t" >/dev/null 2>&1 || missing="$missing $t"; done
  [ -z "$missing" ] || die "missing required tools:$missing"
  ok "tools present: $*"
}

require_config() {
  [ -n "$PROJECT_ID" ] || die "PROJECT_ID is not set (export PROJECT_ID=... or gcloud config set project)"
  case "$REGION" in global|"") die "REGION must be a real region (e.g. us-central1), not '$REGION'";; esac
  local acct
  acct="$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null || true)"
  [ -n "$acct" ] || die "no active gcloud account; run: gcloud auth login"
  ok "project=$PROJECT_ID region=$REGION account=$acct"
}

print_config() {
  cat <<EOF
  PROJECT_ID=$PROJECT_ID  REGION=$REGION
  NETWORK=$NETWORK  SUBNET=$SUBNET ($SUBNET_RANGE)  PROXY_SUBNET=$PROXY_SUBNET ($PROXY_SUBNET_RANGE)
  CLUSTER_NAME=$CLUSTER_NAME  SWP_NAME=$SWP_NAME  SWP_POLICY_NAME=$SWP_POLICY_NAME
  GATEWAY_NAME=$GATEWAY_NAME  AGG_POLICY_NAME=$AGG_POLICY_NAME  BUDGET_POLICY_NAME=$BUDGET_POLICY_NAME
EOF
}

# ---- resource helpers ---------------------------------------------------------------------
# exists <gcloud args...>  -> 0 if `gcloud <args> describe` succeeds
exists() { gcloud "$@" --project="$PROJECT_ID" --format='value(name)' >/dev/null 2>&1; }

record_created() {
  mkdir -p "$(dirname "$STATE_FILE")"
  grep -qxF "$1" "$STATE_FILE" 2>/dev/null || echo "$1" >> "$STATE_FILE"
}

was_created_by_lab() { grep -qxF "$1" "$STATE_FILE" 2>/dev/null; }

# render <template> <output>: substitute ONLY the lab's ${VARS} (never the whole env)
render() {
  mkdir -p "$(dirname "$2")"
  export PROJECT_ID REGION NETWORK SUBNET CLUSTER_NAME SWP_NAME SWP_POLICY_NAME SWP_ADDRESS \
    GATEWAY_NAME K8S_NAMESPACE K8S_SA SWP_BACKEND_NAME EGRESS_POLICY_NAME EXCLUDE_CIDRS_YAML
  envsubst '${PROJECT_ID} ${REGION} ${NETWORK} ${SUBNET} ${CLUSTER_NAME} ${SWP_NAME} \
${SWP_POLICY_NAME} ${SWP_ADDRESS} ${GATEWAY_NAME} ${K8S_NAMESPACE} ${K8S_SA} \
${SWP_BACKEND_NAME} ${EGRESS_POLICY_NAME} ${EXCLUDE_CIDRS_YAML}' < "$1" > "$2"
}

swp_service_uri() {
  echo "//networkservices.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/gateways/${SWP_NAME}"
}

# build_exclude_cidrs: sets EXCLUDE_CIDRS (space list) and EXCLUDE_CIDRS_YAML (yaml list items)
build_exclude_cidrs() {
  local svc pods all c
  svc="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(servicesIpv4Cidr)')"
  pods="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(clusterIpv4Cidr)')"
  [ -n "$svc" ] || die "could not read servicesIpv4Cidr for cluster $CLUSTER_NAME"
  all="$svc $pods $SUBNET_RANGE $PROXY_SUBNET_RANGE $EXTRA_EXCLUDE_CIDRS"
  EXCLUDE_CIDRS=""; EXCLUDE_CIDRS_YAML=""
  for c in $all; do
    case " $EXCLUDE_CIDRS " in *" $c "*) continue;; esac
    echo "$c" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}/[0-9]{1,2}$' || die "invalid CIDR: $c"
    EXCLUDE_CIDRS="${EXCLUDE_CIDRS:+$EXCLUDE_CIDRS }$c"
    EXCLUDE_CIDRS_YAML="${EXCLUDE_CIDRS_YAML:+$EXCLUDE_CIDRS_YAML
}      - \"$c\""
  done
}

# render_policy <policy yaml> <output>: fill PROJECT_ID/REGION/GATEWAY_NAME placeholders
render_policy() {
  mkdir -p "$(dirname "$2")"
  sed -e "s/PROJECT_ID/${PROJECT_ID}/g" -e "s/REGION/${REGION}/g" \
      -e "s/GATEWAY_NAME/${GATEWAY_NAME}/g" "$1" > "$2"
}
