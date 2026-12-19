#!/usr/bin/env bash
# Run the governed cost benchmark as a Kubernetes Job inside the ambient namespace, so its
# Gemini traffic traverses: ambient egress -> Secure Web Proxy -> Agent Gateway -> token policies.
#
#   run_governed.sh <normal|repetitive|retry_loop|runaway>
#
# Validation order (enforced): run `normal` first and confirm in the gateway's telemetry that
# usage is attributed to token group cost-lab-normal (NOT Default). Then re-run the other
# scenarios with ATTRIBUTION_CONFIRMED=yes.
# Only HTTP 429 / blocked_by_budget (enforced_by=agent_gateway) counts as budget enforcement.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
trap 'on_error $LINENO' ERR

scenario="${1:-}"
valid_scenario "$scenario" || die "usage: $(basename "$0") <$(echo "$SCENARIOS" | tr ' ' '|')>"
TIMEOUT_S="${TIMEOUT_S:-1800}"

log "Preflight (enforcement mode: $ENFORCEMENT_MODE)"
validate_enforcement_mode
if [ "$ENFORCEMENT_MODE" = native ]; then
  # Google token-group attribution only exists with native token policies.
  if [ "$scenario" != normal ] && [ "${ATTRIBUTION_CONFIRMED:-}" != yes ]; then
    die "run 'normal' first and confirm usage is attributed to cost-lab-normal (not Default)
       in the gateway telemetry, then re-run with ATTRIBUTION_CONFIRMED=yes"
  fi
else
  lab_mode_banner
fi
require_tools gcloud kubectl envsubst python3
job_vars "$scenario"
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
ok "scenario=$scenario job=$JOB_NAME image=$IMAGE region=$REGION"

log "Create Job $JOB_NAME"
mkdir -p "$BUILD_DIR"
render "$INFRA_DIR/cost_lab_job.yaml" "$BUILD_DIR/job-${COST_LAB_SCENARIO_LABEL}.yaml"
# Jobs are immutable: replace any previous run of this scenario.
kubectl delete job "$JOB_NAME" -n "$K8S_NAMESPACE" --ignore-not-found --wait=true >/dev/null
kubectl apply -f "$BUILD_DIR/job-${COST_LAB_SCENARIO_LABEL}.yaml"

log "Waiting for pod to start"
kubectl wait pod -n "$K8S_NAMESPACE" -l "job-name=$JOB_NAME" \
  --for=jsonpath='{.status.phase}'=Running --timeout=600s >/dev/null 2>&1 || true

log "Streaming logs"
mkdir -p "$INFRA_DIR/.state"
logfile="$INFRA_DIR/.state/job-${COST_LAB_SCENARIO_LABEL}.log"
kubectl logs -f "job/$JOB_NAME" -n "$K8S_NAMESPACE" --pod-running-timeout=10m | tee "$logfile" || true

log "Waiting for Job completion (timeout ${TIMEOUT_S}s)"
deadline=$(( $(date +%s) + TIMEOUT_S )); state=""
while [ "$(date +%s)" -lt "$deadline" ]; do
  succeeded="$(kubectl get job "$JOB_NAME" -n "$K8S_NAMESPACE" -o 'jsonpath={.status.succeeded}')"
  failed="$(kubectl get job "$JOB_NAME" -n "$K8S_NAMESPACE" -o 'jsonpath={.status.failed}')"
  [ "${succeeded:-0}" -ge 1 ] 2>/dev/null && { state=complete; break; }
  [ "${failed:-0}" -ge 1 ] 2>/dev/null && { state=failed; break; }
  sleep 5
done
[ -n "$state" ] || die "Job $JOB_NAME did not finish within ${TIMEOUT_S}s"
[ "$state" = complete ] || die "Job $JOB_NAME failed; see logs above (kubectl describe job $JOB_NAME -n $K8S_NAMESPACE)"
# Re-read full logs (the stream may have started late).
kubectl logs "job/$JOB_NAME" -n "$K8S_NAMESPACE" > "$logfile"

log "Collect results"
summary="$("$INFRA_DIR/collect_results.sh" "$scenario" "$logfile")"
ok "$summary"

log "Final workflow status"
python3 - "$summary" "$scenario" "$ENFORCEMENT_MODE" <<'PY'
import json, sys
rep = json.load(open(sys.argv[1])); scenario, mode = sys.argv[2], sys.argv[3]
run = next(r for r in rep["runs"] if r["mode"] == "governed")
lab = mode == "lab"
print(f"  enforcement     : {run.get('enforcement_mode')}"
      f"  (native_token_policy_available={run.get('native_token_policy_available')})")
if lab:
    print(f"  scenario        : {run['scenario']}  (lab pool; no Google token-group attribution)")
else:
    print(f"  scenario        : {run['scenario']}  (token_group={run.get('token_group')})")
print(f"  final_status    : {run['final_status'].upper()}  ({run['stop_reason']})")
print(f"  requests        : {run['requests_allowed']} allowed / {run['requests_blocked']} blocked"
      f" / {run['requests_error']} error")
print(f"  tokens          : {run['tokens_consumed']:,} consumed / budget {run.get('budget_tokens')}"
      f" / remaining {run.get('budget_remaining')}")
print(f"  blocked         : {run['blocked_by_budget']}  step={run['blocked_at_step']}"
      f"  http_status={run.get('http_status')}  enforced_by={run['enforced_by']}")
blocked = run["final_status"] == "blocked_by_budget"
if lab and run["enforced_by"] == "agent_gateway":
    verdict = "INCONSISTENT: lab mode must never report agent_gateway enforcement."
elif scenario == "normal":
    if run["final_status"] != "completed":
        verdict = "UNEXPECTED: normal should complete within its pool."
    elif lab:
        verdict = ("OK: completed within the LAB pool. Traffic used the Agent Gateway network "
                   "path; there is no Google token-group attribution in lab mode.")
    else:
        verdict = ("OK: completed within budget. NOW confirm in gateway telemetry that usage is "
                   "attributed to cost-lab-normal (not Default) before running other scenarios.")
elif blocked and lab and run["enforced_by"] == "lab_budget_controller":
    verdict = ("BUDGET ENFORCED by the LAB budget controller (synthetic 429) — NOT Google Agent "
               "Gateway token policy.")
elif blocked and not lab and run["enforced_by"] == "agent_gateway":
    verdict = "BUDGET ENFORCED by Google Agent Gateway (HTTP 429 -> blocked_by_budget)."
elif run["final_status"] == "runaway_capped":
    verdict = ("NOT GOVERNED: hit the lab safety cap without a budget block." if not lab else
               "NOT ENFORCED: lab safety cap hit before the lab pool was exhausted (check budget).")
elif run["final_status"] == "error":
    verdict = "ERROR: not budget enforcement (check SWP allow rule / authorization / IAM)."
else:
    verdict = "No budget block occurred (pool larger than usage?). Not counted as enforcement."
print(f"\n  VERDICT: {verdict}")
PY
