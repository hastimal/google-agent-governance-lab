#!/usr/bin/env bash
# Run the governed cost benchmark INSIDE the long-running Agent Identity runner Deployment.
#
#   run_governed.sh <normal|repetitive|retry_loop|runaway|all>
#   (`all` runs normal -> repetitive -> retry_loop -> runaway sequentially)
#
# Flow: render/apply Deployment cost-lab-runner (idempotent) -> wait until Ready -> pick the
# Ready Pod -> `kubectl exec` the existing CLI (`python -m cost_lab run --mode governed ...`)
# with scenario and enforcement mode passed explicitly -> capture stdout -> collect the JSON
# report marker into 02-cost/results/ -> print status + verdict. No Kubernetes Job is created.
#
# Network path: Pod -> ambient -> GCPEgressPolicy -> GCPBackend -> SWP -> Agent Gateway -> Gemini
# native mode: run `normal` first and confirm Google token-group attribution (cost-lab-normal,
#   not Default), then use ATTRIBUTION_CONFIRMED=yes for the others.
# lab mode: budgets enforced by the lab controller; no attribution step.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
trap 'on_error $LINENO' ERR

arg="${1:-}"
if [ "$arg" = all ]; then scenarios="$SCENARIOS"
elif valid_scenario "$arg"; then scenarios="$arg"
else die "usage: $(basename "$0") <$(echo "$SCENARIOS" | tr ' ' '|')|all>"; fi
READY_TIMEOUT="${READY_TIMEOUT:-600s}"

log "Preflight (enforcement mode: $ENFORCEMENT_MODE, identity_mode=$IDENTITY_MODE)"
validate_enforcement_mode
validate_identity_mode
[ "$IDENTITY_MODE" = agent ] && agent_identity_mode_banner
if [ "$ENFORCEMENT_MODE" = native ]; then
  # Google token-group attribution only exists with native token policies.
  if [ "$scenarios" != normal ] && [ "${ATTRIBUTION_CONFIRMED:-}" != yes ]; then
    die "run 'normal' first and confirm usage is attributed to cost-lab-normal (not Default)
       in the gateway telemetry, then re-run with ATTRIBUTION_CONFIRMED=yes"
  fi
else
  lab_mode_banner
fi
require_tools gcloud kubectl envsubst python3
runner_vars
[ -n "$IMAGE" ] || die "no image; run build_and_push.sh first (or export IMAGE=...)"
require_config
resolve_project_number      # Agent Identity annotation needs the numeric project number
gcloud container clusters get-credentials "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" >/dev/null
mode="$(kubectl get namespace "$K8S_NAMESPACE" \
  -o "jsonpath={.metadata.labels.networking\.gke\.io/dataplane-mode}" 2>/dev/null || true)"
[ "$mode" = ambient ] || die "namespace $K8S_NAMESPACE is not ambient-enabled; run setup_gateway.sh"
kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" >/dev/null 2>&1 \
  || die "GCPEgressPolicy $EGRESS_POLICY_NAME missing; traffic would NOT be governed"
ok "namespace $K8S_NAMESPACE ambient + egress policy present"

log "Runner Deployment $RUNNER_NAME (image $IMAGE)"
mkdir -p "$BUILD_DIR" "$STATE_DIR"
manifest="$BUILD_DIR/runner_deployment.yaml"
render "$MANIFEST_DIR/runner_deployment.yaml" "$manifest"
if [ "$IDENTITY_MODE" = agent ]; then
  probs="$(check_runner_deployment "$manifest")$(check_agent_identity_annotations "$manifest" pod_template)"
else
  probs="$(check_runner_deployment "$manifest")"
fi
[ -z "$probs" ] || die "rendered runner Deployment is invalid: $probs"
kubectl apply -f "$manifest" >/dev/null
kubectl rollout status "deployment/$RUNNER_NAME" -n "$K8S_NAMESPACE" --timeout="$READY_TIMEOUT" >&2 \
  || die "runner Deployment did not become Ready (kubectl describe deploy $RUNNER_NAME -n $K8S_NAMESPACE)"
pod="$(runner_pod)"
[ -n "$pod" ] || die "no Ready runner Pod found"
if [ "$IDENTITY_MODE" = agent ]; then
  ok "runner Pod $pod Ready (serviceAccount $K8S_SA, identity_mode=agent [EXPERIMENTAL] $(expected_agent_identity))"
else
  ok "runner Pod $pod Ready (serviceAccount $K8S_SA, identity_mode=workload)"
fi

rc_all=0
for scenario in $scenarios; do
  label="$(scenario_label "$scenario")"
  logfile="$STATE_DIR/runner-${label}.log"
  log "Scenario $scenario: kubectl exec $pod -- python -m cost_lab run --mode governed --scenario $scenario"
  cmd=()
  while IFS= read -r a; do cmd+=("$a"); done < <(runner_exec_cmd "$scenario")
  ec=0
  kubectl exec "$pod" -n "$K8S_NAMESPACE" -c cost-lab -- "${cmd[@]}" | tee "$logfile" || ec=$?
  if [ "$ec" -ne 0 ]; then
    warn "benchmark exec for $scenario exited $ec (see $logfile)"; rc_all=1; continue
  fi
  summary="$("$INFRA_DIR/collect_results.sh" "$scenario" "$logfile")" \
    || { warn "no JSON report collected for $scenario"; rc_all=1; continue; }
  ok "$summary"
  log "Final workflow status: $scenario"
  python3 "$INFRA_DIR/verdict.py" "$summary" "$scenario" "$ENFORCEMENT_MODE"
done
[ "$rc_all" -eq 0 ] || die "one or more scenarios failed (see above)"
