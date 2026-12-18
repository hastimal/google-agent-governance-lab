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

# GKE requirements for the Agent Gateway lab
MIN_GKE_VERSION="${MIN_GKE_VERSION:-1.37.2-gke.1042000}"
RELEASE_CHANNEL="${RELEASE_CHANNEL:-rapid}"
# Agent Gateway protocols (space-separated). Gemini traffic is REST; MCP not required.
AGENT_GATEWAY_PROTOCOLS="${AGENT_GATEWAY_PROTOCOLS:-REST}"

# Container image / Job
AR_REPO="${AR_REPO:-cost-lab}"
IMAGE_NAME="${IMAGE_NAME:-cost-lab}"
IMAGE_FILE="${INFRA_DIR}/.state/image.txt"
COST_LAB_MODEL="${COST_LAB_MODEL:-gemini-3.8-flash}"
COST_LAB_THINKING_LEVEL="${COST_LAB_THINKING_LEVEL:-LOW}"
SCENARIOS="normal repetitive retry_loop runaway"

REQUIRED_APIS="compute.googleapis.com container.googleapis.com networkservices.googleapis.com \
networksecurity.googleapis.com certificatemanager.googleapis.com aiplatform.googleapis.com \
agentregistry.googleapis.com logging.googleapis.com monitoring.googleapis.com \
artifactregistry.googleapis.com cloudbuild.googleapis.com iam.googleapis.com"

# ---- output (all to stderr, so stdout stays clean for machine-readable values) ------------
log()  { printf '\033[1;34m==>\033[0m %s\n' "$*" >&2; }
ok()   { printf '  \033[32m✔\033[0m %s\n' "$*" >&2; }
skip() { printf '  \033[33m•\033[0m %s (already exists, skipping)\n' "$*" >&2; }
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
    GATEWAY_NAME K8S_NAMESPACE K8S_SA SWP_BACKEND_NAME EGRESS_POLICY_NAME EXCLUDE_CIDRS_YAML \
    AGENT_GATEWAY_PROTOCOLS_YAML JOB_NAME IMAGE COST_LAB_SCENARIO COST_LAB_SCENARIO_LABEL \
    COST_LAB_MODEL COST_LAB_THINKING_LEVEL
  envsubst '${PROJECT_ID} ${REGION} ${NETWORK} ${SUBNET} ${CLUSTER_NAME} ${SWP_NAME} \
${SWP_POLICY_NAME} ${SWP_ADDRESS} ${GATEWAY_NAME} ${K8S_NAMESPACE} ${K8S_SA} \
${SWP_BACKEND_NAME} ${EGRESS_POLICY_NAME} ${EXCLUDE_CIDRS_YAML} ${AGENT_GATEWAY_PROTOCOLS_YAML} \
${JOB_NAME} ${IMAGE} ${COST_LAB_SCENARIO} ${COST_LAB_SCENARIO_LABEL} ${COST_LAB_MODEL} \
${COST_LAB_THINKING_LEVEL}' < "$1" > "$2"
}

# ---- GKE / runtime helpers ----------------------------------------------------------------
# ver_ge A B: true if GKE version A >= B (e.g. 1.37.3-gke.100 >= 1.37.2-gke.1042000)
ver_ge() {
  awk -v a="$1" -v b="$2" 'BEGIN {
    gsub(/-gke\./, ".", a); gsub(/-gke\./, ".", b)
    na = split(a, x, /[.-]/); nb = split(b, y, /[.-]/); n = (na > nb) ? na : nb
    for (i = 1; i <= n; i++) { xi = x[i] + 0; yi = y[i] + 0
      if (xi > yi) exit 0; if (xi < yi) exit 1 }
    exit 0 }'
}

# check_cluster_requirements: GKE version >= MIN_GKE_VERSION (fatal), release channel (warn)
check_cluster_requirements() {
  local ver chan
  ver="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(currentMasterVersion)')"
  chan="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(releaseChannel.channel)')"
  [ -n "$ver" ] || die "could not read GKE version for $CLUSTER_NAME"
  ver_ge "$ver" "$MIN_GKE_VERSION" \
    || die "GKE $ver < required $MIN_GKE_VERSION for Agent Gateway; upgrade the control plane"
  ok "GKE version $ver >= $MIN_GKE_VERSION"
  if [ "$(echo "$chan" | tr '[:upper:]' '[:lower:]')" = "$RELEASE_CHANNEL" ]; then
    ok "release channel $chan"
  else
    warn "release channel is '${chan:-none}', ${RELEASE_CHANNEL} is preferred for this Preview lab"
  fi
}

# check_ambient_crds: GCPBackend + GCPEgressPolicy kinds must be served by the cluster
check_ambient_crds() {
  local kinds
  kinds="$(kubectl api-resources --api-group=networking.gke.io -o name 2>/dev/null || true)"
  echo "$kinds" | grep -q '^gcpbackends\.' \
    || die "CRD GCPBackend (networking.gke.io) not found: GKE ambient networking is not enabled"
  echo "$kinds" | grep -q '^gcpegresspolicies\.' \
    || die "CRD GCPEgressPolicy (networking.gke.io) not found: GKE ambient networking is not enabled"
  ok "ambient CRDs present: GCPBackend, GCPEgressPolicy"
}

# Workload Identity Federation principal for the agent's Kubernetes service account
wi_principal() {
  local num
  num="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
  echo "principal://iam.googleapis.com/projects/${num}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/${K8S_NAMESPACE}/sa/${K8S_SA}"
}

valid_scenario() { case " $SCENARIOS " in *" $1 "*) return 0;; *) return 1;; esac; }

# job_vars <scenario>: set JOB_NAME / labels / IMAGE for rendering cost_lab_job.yaml
job_vars() {
  COST_LAB_SCENARIO="$1"
  COST_LAB_SCENARIO_LABEL="$(echo "$1" | tr '_' '-')"
  JOB_NAME="cost-lab-${COST_LAB_SCENARIO_LABEL}"
  IMAGE="${IMAGE:-$(cat "$IMAGE_FILE" 2>/dev/null || true)}"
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
