#!/usr/bin/env bash
# Shared helpers for 02-cost/infra scripts. Sourced, not executed.
# Bash 3.2 compatible (macOS default).

INFRA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODULE_DIR="$(cd "${INFRA_DIR}/.." && pwd)"
MANIFEST_DIR="${INFRA_DIR}/manifests"
POLICY_DIR="${MODULE_DIR}/policies"
STATE_DIR="${COST_LAB_STATE_DIR:-${INFRA_DIR}/.state}"     # local state (git-ignored)
BUILD_DIR="${COST_LAB_BUILD_DIR:-${INFRA_DIR}/.build}"     # rendered manifests (git-ignored)
RESULTS_DIR="${COST_LAB_RESULTS_DIR:-${MODULE_DIR}/results}"
STATE_FILE="${STATE_DIR}/created.txt"  # resources THIS lab created
REPO_ROOT_DIR="$(cd "${MODULE_DIR}/.." && pwd)"
# Python for helper scripts: repo .venv if present (has PyYAML), else python3
if [ -z "${LAB_PYTHON:-}" ]; then
  if [ -x "${REPO_ROOT_DIR}/.venv/bin/python" ]; then LAB_PYTHON="${REPO_ROOT_DIR}/.venv/bin/python"
  else LAB_PYTHON="python3"; fi
fi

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
SWP_CA_POOL="${SWP_CA_POOL:-cost-lab-swp-ca-pool}"
SWP_ROOT_CA="${SWP_ROOT_CA:-cost-lab-swp-root-ca}"
SWP_CERT_NAME="${SWP_CERT_NAME:-cost-lab-swp-cert}"
TRUST_CONFIG_NAME="${TRUST_CONFIG_NAME:-cost-lab-swp-trust}"
SERVER_TLS_POLICY_NAME="${SERVER_TLS_POLICY_NAME:-cost-lab-swp-server-tls}"
TLS_INSPECTION_POLICY_NAME="${TLS_INSPECTION_POLICY_NAME:-cost-lab-swp-tls-inspection}"
GATEWAY_NAME="${GATEWAY_NAME:-cost-governance-gateway}"
AUTHZ_POLICY_NAME="${AUTHZ_POLICY_NAME:-cost-lab-allow-vertex}"
AGG_POLICY_NAME="${AGG_POLICY_NAME:-cost-lab-aggregation}"
BUDGET_POLICY_NAME="${BUDGET_POLICY_NAME:-cost-lab-budget}"
K8S_NAMESPACE="${K8S_NAMESPACE:-cost-lab}"
K8S_SA="${K8S_SA:-cost-lab-agent}"
SWP_BACKEND_NAME="${SWP_BACKEND_NAME:-cost-lab-swp-backend}"
EGRESS_POLICY_NAME="${EGRESS_POLICY_NAME:-cost-lab-egress}"
EXTRA_EXCLUDE_CIDRS="${EXTRA_EXCLUDE_CIDRS:-}"   # space-separated extra internal CIDRs
AMBIENT_LABEL="networking.gke.io/dataplane-mode"
# Explicit internal exclusion for GKE metadata locality (169.254.169.254/32). Kept as our lab's
# explicit internal exclusion alongside Service/Pod/VPC CIDRs, not claimed as verbatim from
# Google's minimal Agent Gateway sample.
GKE_METADATA_CIDR="169.254.169.254/32"
ISTIO_SIDECAR_EXCL_ANN="traffic.sidecar.istio.io/excludeOutboundIPRanges"

# Agent Identity for governed Agent Gateway workloads (runner + metadata smoke Deployment)
RUNNER_NAME="${RUNNER_NAME:-cost-lab-runner}"
SMOKE_DEPLOYMENT_NAME="${SMOKE_DEPLOYMENT_NAME:-cost-lab-metadata-smoke}"
PLAIN_CLIENT_NAME="${PLAIN_CLIENT_NAME:-cost-lab-plain-client}"
SPIFFE_VOLUME="gke-workload-spiffe-credentials"   # injected by inject-podcertificates
SPIFFE_DIR="/var/run/secrets/workload-spiffe-credentials"
CRED_BUNDLE_FILE="x509.credential-bundle.private-key.pem"  # cert chain + Pod private key
AGENT_REGISTRY_LABEL="registry.gke.io/functional-type"
SMOKE_IMAGE="${SMOKE_IMAGE:-curlimages/curl:8.11.1}"
AGENT_IDENTITY_ANNOTATIONS="iam.gke.io/spiffe-identity-type iam.gke.io/identity iam.gke.io/inject-podcertificates"

# GKE requirements for the Agent Gateway lab
MIN_GKE_VERSION="${MIN_GKE_VERSION:-1.37.2-gke.1042000}"
RELEASE_CHANNEL="${RELEASE_CHANNEL:-rapid}"
CLUSTER_VERSION="${CLUSTER_VERSION:-}"           # optional pin; empty = Rapid default
# Lab-safe (small) cluster shape: 1 node, 1 zone
NODE_ZONE="${NODE_ZONE:-${REGION}-a}"
MACHINE_TYPE="${MACHINE_TYPE:-e2-standard-2}"
NUM_NODES="${NUM_NODES:-1}"
DISK_TYPE="${DISK_TYPE:-pd-standard}"
DISK_SIZE_GB="${DISK_SIZE_GB:-50}"
# Agent Gateway `protocols` field (space-separated). The self-managed AgentGateway resource
# schema used here (gcloud beta network-services agent-gateways import) currently accepts only
# MCP / PROTOCOL_UNSPECIFIED. This is a resource-schema value, NOT a statement that the
# cost-lab workload speaks MCP: its Gemini calls are ordinary HTTPS REST.
AGENT_GATEWAY_PROTOCOLS="${AGENT_GATEWAY_PROTOCOLS:-MCP}"
FALLBACK_GATEWAY_PROTOCOLS="MCP PROTOCOL_UNSPECIFIED"

# Container image / Job
AR_REPO="${AR_REPO:-cost-lab}"
IMAGE_NAME="${IMAGE_NAME:-cost-lab}"
IMAGE_FILE="${STATE_DIR}/image.txt"
COST_LAB_MODEL="${COST_LAB_MODEL:-gemini-3.8-flash}"
COST_LAB_MODEL_LOCATION="${COST_LAB_MODEL_LOCATION:-global}"
COST_LAB_THINKING_LEVEL="${COST_LAB_THINKING_LEVEL:-LOW}"
# Runtime-bound tokens (Agent Identity):
#   false (Path B, default): explicitly sets GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=false so ADC
#     uses the standard regional endpoint (${REGION}-aiplatform.googleapis.com), matching the
#     simplest L4 SNI AuthzPolicy on the Agent Gateway.
#   true  (Path A):          google-auth uses certificate-bound tokens against
#     ${REGION}-aiplatform.mtls.googleapis.com, so AuthzPolicy allows that mTLS SNI instead.
ENABLE_RUNTIME_BOUND_TOKEN="${COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN:-false}"
SCENARIOS="normal repetitive retry_loop runaway"

# Identity mode for the governed runner Pod (default: workload):
#   workload: Standard GKE Workload Identity / ADC (supported with Ambient -> SWP preview)
#   agent:    Experimental Managed Agent Identity (iam.gke.io/spiffe-identity-type=agent-identity);
#             currently UNSUPPORTED with Ambient -> SWP preview. Retained for experimentation.
IDENTITY_MODE="${COST_LAB_IDENTITY_MODE:-workload}"
AGENT_IDENTITY_UNSUPPORTED_WARNING="EXPERIMENTAL: Managed Agent Identity + Ambient SWP is currently unsupported in the preview environment and is retained only for experimentation."

# Budget enforcement for governed runs (never switched automatically):
#   native: Google Agent Gateway TokenAggregationPolicy + TokenBudgetPolicy (authoritative)
#   lab:    in-workload LabBudgetController; token policies are NOT created
ENFORCEMENT_MODE="${COST_LAB_ENFORCEMENT_MODE:-native}"
ACCESS_FILE="${STATE_DIR}/token_policy_access.txt"
LAB_MODE_WARNING="LAB ENFORCEMENT MODE: token budgets are enforced by the experiment controller, not Google Agent Gateway."

REQUIRED_APIS="compute.googleapis.com container.googleapis.com networkservices.googleapis.com \
networksecurity.googleapis.com certificatemanager.googleapis.com privateca.googleapis.com \
gkehub.googleapis.com trafficdirector.googleapis.com telemetry.googleapis.com \
serviceextensions.googleapis.com iap.googleapis.com modelarmor.googleapis.com \
aiplatform.googleapis.com agentregistry.googleapis.com logging.googleapis.com \
monitoring.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
iam.googleapis.com"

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
  CLUSTER_NAME=$CLUSTER_NAME  SWP_NAME=$SWP_NAME ($SWP_ADDRESS)  SWP_POLICY_NAME=$SWP_POLICY_NAME
  SWP_MTLS: ca_pool=$SWP_CA_POOL  cert=$SWP_CERT_NAME  trust=$TRUST_CONFIG_NAME  tls=$SERVER_TLS_POLICY_NAME
  CLUSTER: $MACHINE_TYPE x$NUM_NODES in $NODE_ZONE, $DISK_TYPE ${DISK_SIZE_GB}GB, $RELEASE_CHANNEL, GKE >= $MIN_GKE_VERSION
  RECREATE_CLUSTER=${RECREATE_CLUSTER:-no}  REPLACE_WRONG_GATEWAY=${REPLACE_WRONG_GATEWAY:-no}
  GATEWAY_NAME=$GATEWAY_NAME  AUTHZ_POLICY_NAME=$AUTHZ_POLICY_NAME (SNI=$(vertex_endpoint_host), bound_token=$ENABLE_RUNTIME_BOUND_TOKEN)
  IDENTITY_MODE=$IDENTITY_MODE  TOKEN_POLICIES: $AGG_POLICY_NAME / $BUDGET_POLICY_NAME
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
  validate_identity_mode
  VERTEX_ENDPOINT_HOST="$(vertex_endpoint_host)"
  if [ "$ENABLE_RUNTIME_BOUND_TOKEN" = true ]; then
    INJECT_PODCERTS_YAML=$'\n        iam.gke.io/inject-podcertificates: "true"'
  else
    INJECT_PODCERTS_YAML=""
  fi
  if [ "$IDENTITY_MODE" = agent ]; then
    RUNNER_IDENTITY_ANNOTATIONS_YAML=$'\n      annotations:\n        iam.gke.io/spiffe-identity-type: "agent-identity"\n        iam.gke.io/identity: "spiffe://agents.global.proj-'"${PROJECT_NUMBER}"'.system.id.goog/*"'"${INJECT_PODCERTS_YAML}"
  else
    RUNNER_IDENTITY_ANNOTATIONS_YAML=""
  fi
  export PROJECT_ID REGION NETWORK SUBNET CLUSTER_NAME SWP_NAME SWP_POLICY_NAME SWP_ADDRESS \
    SWP_CA_POOL SWP_ROOT_CA SWP_CERT_NAME TRUST_CONFIG_NAME SERVER_TLS_POLICY_NAME \
    TLS_INSPECTION_POLICY_NAME AUTHZ_POLICY_NAME VERTEX_ENDPOINT_HOST ENABLE_RUNTIME_BOUND_TOKEN \
    INJECT_PODCERTS_YAML RUNNER_IDENTITY_ANNOTATIONS_YAML IDENTITY_MODE \
    GATEWAY_NAME K8S_NAMESPACE K8S_SA SWP_BACKEND_NAME EGRESS_POLICY_NAME EXCLUDE_CIDRS_YAML \
    AGENT_GATEWAY_PROTOCOLS_YAML IMAGE \
    COST_LAB_MODEL COST_LAB_THINKING_LEVEL ENFORCEMENT_MODE NATIVE_TOKEN_POLICY_AVAILABLE \
    PROJECT_NUMBER SMOKE_DEPLOYMENT_NAME PLAIN_CLIENT_NAME SMOKE_IMAGE RUNNER_NAME
  envsubst '${PROJECT_ID} ${REGION} ${NETWORK} ${SUBNET} ${CLUSTER_NAME} ${SWP_NAME} \
${SWP_POLICY_NAME} ${SWP_ADDRESS} ${SWP_CA_POOL} ${SWP_ROOT_CA} ${SWP_CERT_NAME} \
${TRUST_CONFIG_NAME} ${SERVER_TLS_POLICY_NAME} ${TLS_INSPECTION_POLICY_NAME} \
${AUTHZ_POLICY_NAME} ${VERTEX_ENDPOINT_HOST} ${ENABLE_RUNTIME_BOUND_TOKEN} \
${INJECT_PODCERTS_YAML} ${RUNNER_IDENTITY_ANNOTATIONS_YAML} ${IDENTITY_MODE} \
${GATEWAY_NAME} ${K8S_NAMESPACE} ${K8S_SA} \
${SWP_BACKEND_NAME} ${EGRESS_POLICY_NAME} ${EXCLUDE_CIDRS_YAML} ${AGENT_GATEWAY_PROTOCOLS_YAML} \
${IMAGE} ${COST_LAB_MODEL} \
${COST_LAB_THINKING_LEVEL} ${ENFORCEMENT_MODE} ${NATIVE_TOKEN_POLICY_AVAILABLE} ${PROJECT_NUMBER} \
${SMOKE_DEPLOYMENT_NAME} ${PLAIN_CLIENT_NAME} ${SMOKE_IMAGE} ${RUNNER_NAME}' < "$1" > "$2"
}

# ---- Agent Gateway protocol schema ---------------------------------------------------------
# gateway_schema_file: the installed gcloud's AgentGateway schema (v1beta1, as used by import)
gateway_schema_file() {
  local root f
  root="${GCLOUD_SDK_ROOT:-$(gcloud info --format='value(installation.sdk_root)' 2>/dev/null || true)}"
  for f in "$root/lib/googlecloudsdk/schemas/networkservices/v1beta1/AgentGateway.yaml" \
           "$root/lib/googlecloudsdk/schemas/networkservices/v1/AgentGateway.yaml"; do
    [ -f "$f" ] && { echo "$f"; return 0; }
  done
  return 1
}

# protocols_from_schema <file>: enum values of the top-level `protocols` property
protocols_from_schema() {
  awk '
    /^  protocols:/            { inp = 1; next }
    inp && /^  [A-Za-z]/       { exit }             # next top-level property
    inp && /^ +enum:/          { ine = 1; next }
    inp && ine && /^ +- /      { sub(/^ +- /, ""); gsub(/["\047]/, ""); printf "%s ", $0; next }
    inp && ine                 { ine = 0 }
  ' "$1" | sed 's/ $//'
}

# load_supported_gateway_protocols: sets SUPPORTED_GATEWAY_PROTOCOLS from the installed gcloud
# schema, else the known-good fallback; GATEWAY_PROTOCOLS_SOURCE says which (no subshell).
load_supported_gateway_protocols() {
  local f="" vals=""
  if f="$(gateway_schema_file)"; then vals="$(protocols_from_schema "$f")"; fi
  if [ -n "$vals" ]; then
    SUPPORTED_GATEWAY_PROTOCOLS="$vals"; GATEWAY_PROTOCOLS_SOURCE="gcloud schema ${f#*schemas/}"
  else
    SUPPORTED_GATEWAY_PROTOCOLS="$FALLBACK_GATEWAY_PROTOCOLS"
    GATEWAY_PROTOCOLS_SOURCE="built-in fallback (gcloud schema not found)"
  fi
}

# validate_gateway_protocols: fail BEFORE any gcloud mutation if a value is unsupported
validate_gateway_protocols() {
  local allowed p
  [ -n "$AGENT_GATEWAY_PROTOCOLS" ] || die "AGENT_GATEWAY_PROTOCOLS is empty (use MCP)"
  load_supported_gateway_protocols; allowed="$SUPPORTED_GATEWAY_PROTOCOLS"
  for p in $AGENT_GATEWAY_PROTOCOLS; do
    case " $allowed " in
      *" $p "*) ;;
      *) die "AGENT_GATEWAY_PROTOCOLS value '$p' is not accepted by the self-managed Agent \
Gateway schema. Allowed: $allowed (source: $GATEWAY_PROTOCOLS_SOURCE). Note: this \
field does not describe the workload's traffic; Gemini REST calls work with MCP here.";;
    esac
  done
  ok "Agent Gateway protocols '$AGENT_GATEWAY_PROTOCOLS' allowed by $GATEWAY_PROTOCOLS_SOURCE"
}

# render_protocols: AGENT_GATEWAY_PROTOCOLS -> YAML list items for agent_gateway.yaml
render_protocols() {
  local p
  AGENT_GATEWAY_PROTOCOLS_YAML=""
  for p in $AGENT_GATEWAY_PROTOCOLS; do
    AGENT_GATEWAY_PROTOCOLS_YAML="${AGENT_GATEWAY_PROTOCOLS_YAML:+$AGENT_GATEWAY_PROTOCOLS_YAML
}  - $p"
  done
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

# cluster_field <format-expr>: one value from `clusters describe`
cluster_field() {
  gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format="value($1)" 2>/dev/null || true
}

# ambient_crds_served: 0 if GCPBackend + GCPEgressPolicy are served (needs kubectl creds)
ambient_crds_served() {
  local kinds
  kinds="$(kubectl api-resources --api-group=networking.gke.io -o name 2>/dev/null || true)"
  echo "$kinds" | grep -q '^gcpbackends\.' && echo "$kinds" | grep -q '^gcpegresspolicies\.'
}

# cluster_problems: print one line per incompatibility of the existing cluster (empty = OK).
# Ambient networking has no reliable describe field, so it is checked via its CRDs.
cluster_problems() {
  local ver chan dp wi
  ver="$(cluster_field currentMasterVersion)"
  chan="$(cluster_field releaseChannel.channel | tr '[:upper:]' '[:lower:]')"
  dp="$(cluster_field networkConfig.datapathProvider)"
  wi="$(cluster_field workloadIdentityConfig.workloadPool)"
  if [ -z "$ver" ] || ! ver_ge "$ver" "$MIN_GKE_VERSION"; then
    echo "GKE version '${ver:-unknown}' < $MIN_GKE_VERSION"; fi
  [ "$chan" = "$RELEASE_CHANNEL" ] || echo "release channel '${chan:-none}' != $RELEASE_CHANNEL"
  [ "$dp" = ADVANCED_DATAPATH ] || echo "Dataplane V2 not enabled (datapathProvider='${dp:-legacy}')"
  [ "$wi" = "${PROJECT_ID}.svc.id.goog" ] || echo "Workload Identity not enabled (workloadPool='${wi}')"
  if gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
      --project="$PROJECT_ID" >/dev/null 2>&1; then
    ambient_crds_served || echo "Ambient networking not enabled (GCPBackend/GCPEgressPolicy CRDs not served)"
  else
    echo "cannot get kubectl credentials for the cluster"
  fi
}

# create_lab_cluster: small Standard cluster with everything the governed lab needs
create_lab_cluster() {
  local version_flag=""
  [ -n "$CLUSTER_VERSION" ] && version_flag="--cluster-version=$CLUSTER_VERSION"
  # shellcheck disable=SC2086
  gcloud container clusters create "$CLUSTER_NAME" \
    --project="$PROJECT_ID" --region="$REGION" --node-locations="$NODE_ZONE" \
    --release-channel="$RELEASE_CHANNEL" $version_flag \
    --machine-type="$MACHINE_TYPE" --num-nodes="$NUM_NODES" \
    --disk-type="$DISK_TYPE" --disk-size="$DISK_SIZE_GB" \
    --network="$NETWORK" --subnetwork="$SUBNET" --enable-ip-alias \
    --enable-dataplane-v2 --enable-ambient-networking --gateway-api=standard \
    --workload-pool="${PROJECT_ID}.svc.id.goog" --enable-fleet \
    --labels=lab=cost-lab
}

# delete_cluster_and_wait: synchronous delete, then poll until it is really gone
delete_cluster_and_wait() {
  gcloud container clusters delete "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --quiet
  local i=0
  while exists container clusters describe "$CLUSTER_NAME" --region="$REGION"; do
    i=$((i + 1)); [ "$i" -le 120 ] || die "cluster $CLUSTER_NAME still exists after 20 min"
    sleep 10
  done
}

# forget_k8s_state: Kubernetes objects vanish with their cluster
forget_k8s_state() {
  [ -f "$STATE_FILE" ] || return 0
  grep -v '^k8s-' "$STATE_FILE" > "$STATE_FILE.tmp" || true
  mv "$STATE_FILE.tmp" "$STATE_FILE"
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
  num="$(project_number)"
  echo "principal://iam.googleapis.com/projects/${num}/locations/global/workloadIdentityPools/${PROJECT_ID}.svc.id.goog/subject/ns/${K8S_NAMESPACE}/sa/${K8S_SA}"
}

# Agent Identity IAM principal for the governed workload Pod (used when Pod has spiffe-identity-type=agent-identity)
agent_identity_principal() {
  local num
  num="$(project_number)"
  echo "principal://agents.global.proj-${num}.system.id.goog/resources/container/projects/${num}/locations/${REGION}/clusters/${CLUSTER_NAME}/ns/${K8S_NAMESPACE}/sa/${K8S_SA}"
}

# validate_identity_mode: must be "workload" (default, supported) or "agent" (experimental)
validate_identity_mode() {
  case "$IDENTITY_MODE" in
    workload|agent) ;;
    *) die "COST_LAB_IDENTITY_MODE='$IDENTITY_MODE' is invalid; use workload or agent";;
  esac
}

agent_identity_mode_banner() {
  printf '\033[1;33m%s\033[0m\n' "!!! ${AGENT_IDENTITY_UNSUPPORTED_WARNING}" >&2
}

# validate_runtime_bound_token_mode: must be explicit "true" (Path A) or "false" (Path B)
validate_runtime_bound_token_mode() {
  case "$ENABLE_RUNTIME_BOUND_TOKEN" in
    true|false) ;;
    *) die "COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN='$ENABLE_RUNTIME_BOUND_TOKEN' is invalid; use true or false";;
  esac
}

# vertex_endpoint_host: regional Vertex AI SNI matching COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN
vertex_endpoint_host() {
  validate_runtime_bound_token_mode
  if [ "$ENABLE_RUNTIME_BOUND_TOKEN" = true ]; then
    echo "${REGION}-aiplatform.mtls.googleapis.com"
  else
    echo "${REGION}-aiplatform.googleapis.com"
  fi
}

valid_scenario() { case " $SCENARIOS " in *" $1 "*) return 0;; *) return 1;; esac; }

# runner_vars: values for rendering manifests/runner_deployment.yaml
runner_vars() {
  NATIVE_TOKEN_POLICY_AVAILABLE="$(native_token_policy_flag)"
  IMAGE="${IMAGE:-$(cat "$IMAGE_FILE" 2>/dev/null || true)}"
}

# scenario_label <scenario>: k8s/file-safe label (retry_loop -> retry-loop)
scenario_label() { echo "$1" | tr '_' '-'; }

# runner_pod: name of a Ready runner Pod (empty if none)
runner_pod() {
  kubectl get pods -n "$K8S_NAMESPACE" -l app=cost-lab-runner \
    -o jsonpath='{range .items[?(@.status.containerStatuses[0].ready==true)]}{.metadata.name}{"\n"}{end}' \
    2>/dev/null | head -1
}

# runner_exec_cmd <scenario>: argv (one per line) for the in-Pod benchmark; mode + bound-token choice passed explicitly
runner_exec_cmd() {
  validate_runtime_bound_token_mode
  printf '%s\n' env "COST_LAB_ENFORCEMENT_MODE=$ENFORCEMENT_MODE" \
    "COST_LAB_NATIVE_TOKEN_POLICY_AVAILABLE=$NATIVE_TOKEN_POLICY_AVAILABLE" \
    "COST_LAB_MODEL_LOCATION=$COST_LAB_MODEL_LOCATION" \
    "GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=$ENABLE_RUNTIME_BOUND_TOKEN" \
    python -m cost_lab run --mode governed --scenario "$1" --emit-json --out /tmp/results
}

# cleanup_egress_before_cluster_delete: delete GCPEgressPolicy + GCPBackend BEFORE deleting
# a cluster so GKE's controller removes the backing Traffic Director EgressRouting resource.
# Deleting a cluster with an active GCPEgressPolicy orphans the EgressRouting bound to the
# cluster/namespace name, which then collides with any future cluster of the same name.
cleanup_egress_before_cluster_delete() {
  if ! gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
      --project="$PROJECT_ID" >/dev/null 2>&1; then
    return 0
  fi
  if kubectl get gcpegresspolicy -n "$K8S_NAMESPACE" >/dev/null 2>&1; then
    kubectl delete gcpegresspolicy --all -n "$K8S_NAMESPACE" --ignore-not-found --wait=true || true
    kubectl delete gcpbackend --all -n "$K8S_NAMESPACE" --ignore-not-found --wait=true || true
    # Allow GKE's controller time to issue the internal networkservices EgressRouting delete
    sleep "${EGRESS_CLEANUP_WAIT_SECONDS:-15}"
  fi
}

swp_service_uri() {
  echo "//networkservices.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/gateways/${SWP_NAME}"
}

# build_exclude_cidrs: sets EXCLUDE_CIDRS (space list) and EXCLUDE_CIDRS_YAML (yaml list items)
build_exclude_cidrs() {
  local svc pods cluster_subnet_uri cluster_subnet_name cluster_subnet_cidr all c
  svc="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(servicesIpv4Cidr)')"
  pods="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(clusterIpv4Cidr)')"
  cluster_subnet_uri="$(gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
    --project="$PROJECT_ID" --format='value(networkConfig.subnetwork)' 2>/dev/null || true)"
  cluster_subnet_cidr=""
  if [ -n "$cluster_subnet_uri" ]; then
    cluster_subnet_name="${cluster_subnet_uri##*/}"
    cluster_subnet_cidr="$(gcloud compute networks subnets describe "$cluster_subnet_name" \
      --region="$REGION" --project="$PROJECT_ID" --format='value(ipCidrRange)' 2>/dev/null || true)"
  fi
  [ -n "$svc" ] || die "could not read servicesIpv4Cidr for cluster $CLUSTER_NAME"
  all="$GKE_METADATA_CIDR $svc $pods $cluster_subnet_cidr $SUBNET_RANGE $PROXY_SUBNET_RANGE $EXTRA_EXCLUDE_CIDRS"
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

# ---- enforcement mode / token policies ----------------------------------------------------
validate_enforcement_mode() {
  case "$ENFORCEMENT_MODE" in
    native|lab) ;;
    *) die "COST_LAB_ENFORCEMENT_MODE='$ENFORCEMENT_MODE' is invalid; use native or lab";;
  esac
}

lab_mode_banner() {
  printf '\033[1;33m%s\033[0m\n' "!!! ${LAB_MODE_WARNING}" >&2
  printf '%s\n' "    Google Agent Gateway networking is used; TokenAggregationPolicy/TokenBudgetPolicy are NOT." >&2
}

# native_token_policy_flag: true|false|unknown from the last check_token_policy_access.sh
native_token_policy_flag() {
  case "$(cat "$ACCESS_FILE" 2>/dev/null || true)" in
    AVAILABLE) echo true;;
    UNAVAILABLE_METHOD|PERMISSION_DENIED) echo false;;
    *) [ "$ENFORCEMENT_MODE" = native ] && echo true || echo unknown;;
  esac
}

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

# setup_token_policies: native -> create both (fatal on failure, no fallback to lab);
#                       lab    -> skip with a loud warning.
setup_token_policies() {
  validate_enforcement_mode
  if [ "$ENFORCEMENT_MODE" = lab ]; then
    lab_mode_banner
    warn "SKIPPED TokenAggregationPolicy $AGG_POLICY_NAME and TokenBudgetPolicy $BUDGET_POLICY_NAME (lab mode)"
    return 0
  fi
  render_policy "$POLICY_DIR/token_aggregation_policy.yaml" "$BUILD_DIR/token_aggregation_policy.yaml"
  apply_token_policy aggregation "$AGG_POLICY_NAME" "$BUILD_DIR/token_aggregation_policy.yaml" \
    "token-aggregation-policy:$AGG_POLICY_NAME"
  render_policy "$POLICY_DIR/token_budget_policy.yaml" "$BUILD_DIR/token_budget_policy.yaml"
  apply_token_policy budget "$BUDGET_POLICY_NAME" "$BUILD_DIR/token_budget_policy.yaml" \
    "token-budget-policy:$BUDGET_POLICY_NAME"
}

# verify_token_policies: caller defines pass/fail/skipped. native requires both policies;
# lab marks them SKIPPED (Preview unavailable), never failed.
verify_token_policies() {
  local target k name rc pj err bj="" pool
  if [ "$ENFORCEMENT_MODE" = lab ]; then
    skipped "TokenAggregationPolicy $AGG_POLICY_NAME: SKIPPED (Preview unavailable; lab enforcement mode)"
    skipped "TokenBudgetPolicy $BUDGET_POLICY_NAME: SKIPPED (Preview unavailable; lab enforcement mode)"
    return 0
  fi
  target="agentGateways/${GATEWAY_NAME}"
  mkdir -p "$BUILD_DIR"
  for kind in aggregation:"$AGG_POLICY_NAME" budget:"$BUDGET_POLICY_NAME"; do
    k="${kind%%:*}"; name="${kind#*:}"; rc=0; err="$BUILD_DIR/policy-$k.err"
    pj="$("$LAB_PYTHON" "$INFRA_DIR/token_policy.py" describe --kind "$k" --name "$name" \
      --project "$PROJECT_ID" --location "$REGION" 2>"$err")" || rc=$?
    case "$rc" in
      0)  pass "token $k policy $name exists in $REGION";;
      20) fail "token $k policy $name not found in $REGION"; continue;;
      11) fail "token $k policy: method unavailable ($(tail -1 "$err"))"; continue;;
      12) fail "token $k policy: permission denied ($(tail -1 "$err"))"; continue;;
      *)  fail "token $k policy $name: describe failed ($(tail -1 "$err"))"; continue;;
    esac
    if printf '%s' "$pj" | grep -q "locations/${REGION}/${target}"; then
      pass "$name targets ${target} in ${REGION}"
    else
      fail "$name does not target locations/${REGION}/${target}"
    fi
    [ "$k" = budget ] && bj="$pj"
  done
  for pool in pool-normal pool-repetitive pool-retry pool-runaway; do
    if printf '%s' "$bj" | grep -q "\"$pool\""; then pass "budget pool $pool"
    else fail "budget pool $pool missing"; fi
  done
}

# ---- Secure Web Proxy policy/rule (installed gcloud: import/export/list/delete only) ------
# swp_policy_exists: exact-name match from `list` (no `describe` on this CLI surface)
swp_policy_exists() {
  local n
  for n in $(gcloud network-security gateway-security-policies list --location="$REGION" \
      --project="$PROJECT_ID" --format='value(name)' 2>/dev/null); do
    [ "${n##*/}" = "$SWP_POLICY_NAME" ] && return 0
  done
  return 1
}

# swp_policy_export <dest> / swp_rule_export <rule> <dest>: export to YAML (0 = exists)
swp_policy_export() {
  gcloud network-security gateway-security-policies export "$SWP_POLICY_NAME" \
    --location="$REGION" --project="$PROJECT_ID" --destination="$1" >/dev/null 2>&1
}
swp_rule_export() {
  gcloud network-security gateway-security-policies rules export "$1" \
    --gateway-security-policy="$SWP_POLICY_NAME" --location="$REGION" \
    --project="$PROJECT_ID" --destination="$2" >/dev/null 2>&1
}

# gateway_backed_by_swp <agent-gateway json/yaml file>: accepts canonical
# //networkservices.googleapis.com/projects/P/locations/R/gateways/SWP and short forms
# The API may return the project NUMBER instead of the ID; both are accepted (full-path match).
# Prints "OK <matched form>" on success, problems otherwise. Read-only.
project_number() {
  [ -n "${PROJECT_NUMBER:-}" ] && { echo "$PROJECT_NUMBER"; return 0; }
  gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)' 2>/dev/null || true
}
gateway_backed_by_swp() {
  local num
  num="$(project_number)"
  "$LAB_PYTHON" "$INFRA_DIR/swp_check.py" gateway-ref "$1" --project "$PROJECT_ID" \
    --region "$REGION" --swp "$SWP_NAME" ${num:+--project-number "$num"}
}

# ---- Agent Identity -------------------------------------------------------------------------
# resolve_project_number: sets PROJECT_NUMBER (numeric) or dies; needed for the SPIFFE identity
resolve_project_number() {
  PROJECT_NUMBER="$(project_number)"
  case "$PROJECT_NUMBER" in
    ''|*[!0-9]*) die "could not resolve the numeric project number for $PROJECT_ID \
(needed for the Agent Identity annotation); set PROJECT_NUMBER=...";;
  esac
}

expected_agent_identity() {
  echo "spiffe://agents.global.proj-${PROJECT_NUMBER}.system.id.goog/*"
}

# check_agent_identity_annotations <rendered manifest> <yaml path to annotations> [require_podcerts=auto]:
# prints one problem per line (empty = OK). Path: "pod_template" (Deployment) or "pod" (Pod).
# require_podcerts: "true" (must be present), "false" (must be absent), or default "auto"
# (follows ENABLE_RUNTIME_BOUND_TOKEN). Also asserts the legacy Istio sidecar annotation is absent.
check_agent_identity_annotations() {
  local req_certs="${3:-$ENABLE_RUNTIME_BOUND_TOKEN}"
  "$LAB_PYTHON" - "$1" "$2" "$(expected_agent_identity)" "$ISTIO_SIDECAR_EXCL_ANN" "$req_certs" <<'PY'
import sys, yaml
doc = yaml.safe_load(open(sys.argv[1]))
where, ident, dead_ann, req_certs = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
meta = doc["spec"]["template"]["metadata"] if where == "pod_template" else doc["metadata"]
ann = meta.get("annotations") or {}
want = {"iam.gke.io/spiffe-identity-type": "agent-identity",
        "iam.gke.io/identity": ident}
if req_certs == "true":
    want["iam.gke.io/inject-podcertificates"] = "true"
for k, v in want.items():
    got = ann.get(k)
    if got != v:
        print(f"annotation {k}={got!r}, expected {v!r}")
if req_certs == "false" and "iam.gke.io/inject-podcertificates" in ann:
    print("annotation iam.gke.io/inject-podcertificates must be omitted in unbound-token mode (Path B)")
if dead_ann in ann:
    print(f"dead Istio sidecar annotation {dead_ann} present (not used by GKE Ambient)")
PY
}

# check_runner_deployment <rendered runner_deployment.yaml>: one problem per line (empty = OK)
check_runner_deployment() {
  validate_runtime_bound_token_mode
  "$LAB_PYTHON" - "$1" "$K8S_NAMESPACE" "$K8S_SA" "$AGENT_REGISTRY_LABEL" \
    "$ENABLE_RUNTIME_BOUND_TOKEN" "$ISTIO_SIDECAR_EXCL_ANN" <<'PY'
import sys, yaml
d = yaml.safe_load(open(sys.argv[1])); ns, sa, reg, bound_tok, dead_ann = sys.argv[2:7]
p = []
if d.get("kind") != "Deployment": p.append(f"kind is {d.get('kind')!r}, expected Deployment")
if d["metadata"].get("namespace") != ns: p.append(f"namespace {d['metadata'].get('namespace')!r} != {ns!r} (would NOT be governed)")
if (d["metadata"].get("labels") or {}).get(reg) != "AGENT": p.append(f"Deployment label {reg}=AGENT missing")
spec = d["spec"]
if spec.get("replicas") != 1: p.append(f"replicas {spec.get('replicas')} != 1")
ann = (spec["template"].get("metadata") or {}).get("annotations") or {}
if dead_ann in ann: p.append(f"dead Istio sidecar annotation {dead_ann} present on runner pod template")
pod = spec["template"]["spec"]
if pod.get("serviceAccountName") != sa: p.append(f"serviceAccountName {pod.get('serviceAccountName')!r} != {sa!r}")
c = pod["containers"][0]
if c.get("command") != ["sleep", "infinity"]: p.append(f"container must idle (sleep infinity), got {c.get('command')}")
env = {e["name"]: e.get("value") for e in c.get("env", [])}
if env.get("COST_LAB_GATEWAY_MODE") != "regional_endpoint": p.append("COST_LAB_GATEWAY_MODE != regional_endpoint")
if env.get("GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN") != bound_tok:
    p.append(f"GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN={env.get('GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN')!r}, expected {bound_tok!r}")
if any("KEY" in k.upper() for k in env): p.append("manifest references an API key")
print("\n".join(p))
PY
}

# ---- SWP frontend mTLS & Agent Gateway AuthzPolicy helpers ---------------------------------
# build_trust_config_yaml <ca_pem_file> [<additional_pem_file> ...] <output_yaml>
# Formats one or more PEM files (splitting multi-cert bundles cleanly) into Certificate Manager
# TrustConfig schema (`trustStores[0].trustAnchors[*].pemCertificate`). Never prints PEM material.
build_trust_config_yaml() {
  "$LAB_PYTHON" - "$@" <<'PY'
import re, sys, yaml
*pem_files, out_path = sys.argv[1:]
anchors, seen = [], set()
for pf in pem_files:
    text = open(pf, encoding="utf-8").read()
    for blk in re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", text, re.S):
        norm = blk.strip() + "\n"
        if norm not in seen:
            seen.add(norm)
            anchors.append({"pemCertificate": norm})
if not anchors:
    sys.exit("no PEM certificates found to build TrustConfig")
with open(out_path, "w", encoding="utf-8") as fh:
    yaml.safe_dump({"trustStores": [{"trustAnchors": anchors}]}, fh, sort_keys=False)
PY
}

# ensure_wi_pool_shared_ca: verify ${PROJECT_ID}.svc.id.goog has useDefaultSharedCa: true;
# if missing/false, configure it idempotently with `gcloud iam workload-identity-pools update`.
ensure_wi_pool_shared_ca() {
  local pool="${PROJECT_ID}.svc.id.goog" f="$BUILD_DIR/wi_pool_ca.yaml"
  mkdir -p "$BUILD_DIR"
  gcloud iam workload-identity-pools describe "$pool" --location=global \
    --project="$PROJECT_ID" --format='yaml(inlineCertificateIssuanceConfig)' > "$f"
  if "$LAB_PYTHON" "$INFRA_DIR/swp_check.py" shared-ca "$f" >/dev/null 2>&1; then
    skip "Workload Identity pool $pool (useDefaultSharedCa=true)"
    return 0
  fi
  gcloud iam workload-identity-pools update "$pool" --location=global \
    --use-default-shared-ca --project="$PROJECT_ID" >/dev/null
  gcloud iam workload-identity-pools describe "$pool" --location=global \
    --project="$PROJECT_ID" --format='yaml(inlineCertificateIssuanceConfig)' > "$f"
  "$LAB_PYTHON" "$INFRA_DIR/swp_check.py" shared-ca "$f" \
    || die "Workload Identity pool $pool still lacks useDefaultSharedCa=true after update"
  ok "Workload Identity pool $pool updated (useDefaultSharedCa=true)"
}

# extract_cluster_spiffe_trust_bundle <dest_pem>: if the cluster has an Agent Identity pod or
# can briefly read `<TRUST_DOMAIN>.spiffe-trust-bundle.pem`, append that public root CA anchor
# so TrustConfig covers both the Private CA root and the GKE SPIFFE trust domain root.
extract_cluster_spiffe_trust_bundle() {
  local dest=$1 td="agents.global.proj-${PROJECT_NUMBER}.system.id.goog" pod=""
  pod="$(runner_pod 2>/dev/null || true)"
  if [ -n "$pod" ]; then
    kubectl exec "$pod" -n "$K8S_NAMESPACE" -c cost-lab -- \
      cat "$SPIFFE_DIR/${td}.spiffe-trust-bundle.pem" > "$dest" 2>/dev/null && [ -s "$dest" ] && return 0
  fi
  rm -f "$dest"
  return 1
}

# swp_gateway_check <json_or_yaml_file>: 0 if SWP gateway has ports [443,80], cert, serverTlsPolicy, policy, subnet
swp_gateway_check() {
  local num
  num="$(project_number)"
  "$LAB_PYTHON" "$INFRA_DIR/swp_check.py" swp-gateway "$1" --project "$PROJECT_ID" \
    --region "$REGION" --swp "$SWP_NAME" --cert "$SWP_CERT_NAME" \
    --server-tls-policy "$SERVER_TLS_POLICY_NAME" --policy "$SWP_POLICY_NAME" \
    --subnetwork "$SUBNET" ${num:+--project-number "$num"}
}

# authz_policy_import / describe / delete: use `gcloud beta network-security authz-policies`
# because `networkRules` (L4 SNI matching on AgentGateway) is in the v1beta1 schema.
authz_policy_exists() {
  exists beta network-security authz-policies describe "$AUTHZ_POLICY_NAME" --location="$REGION"
}
authz_policy_describe() {
  gcloud beta network-security authz-policies describe "$AUTHZ_POLICY_NAME" \
    --location="$REGION" --project="$PROJECT_ID" --format=json
}
authz_policy_import() {
  gcloud beta network-security authz-policies import "$AUTHZ_POLICY_NAME" \
    --source="$1" --location="$REGION" --project="$PROJECT_ID"
}

