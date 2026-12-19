#!/usr/bin/env bash
# Detect whether this project can use Google's Preview Token Management API
# (TokenAggregationPolicy / TokenBudgetPolicy). Read-only.
#
# Prints exactly one of: AVAILABLE | UNAVAILABLE_METHOD | PERMISSION_DENIED | ERROR
# Exit codes:             0          3                    4                   5
#
# This NEVER switches COST_LAB_ENFORCEMENT_MODE. It only records the result in
# infra/.state/token_policy_access.txt so runs can report native_token_policy_available.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

require_tools gcloud
require_config
rc=0
status="$("$LAB_PYTHON" "$INFRA_DIR/token_policy.py" probe --project "$PROJECT_ID" \
  --location "$REGION")" || rc=$?
mkdir -p "$(dirname "$ACCESS_FILE")"
echo "$status" > "$ACCESS_FILE"
case "$status" in
  AVAILABLE)
    ok "Token Management API reachable in $PROJECT_ID/$REGION"
    echo "  -> COST_LAB_ENFORCEMENT_MODE=native is possible." >&2;;
  UNAVAILABLE_METHOD)
    warn "Token Management API returns 'Method not found' via gcloud AND REST v1alpha1"
    echo "  -> Preview likely not enabled for this project. Native mode will fail;" >&2
    echo "     use COST_LAB_ENFORCEMENT_MODE=lab explicitly if you want to continue." >&2;;
  PERMISSION_DENIED)
    warn "Permission denied: grant Network Security admin rights, then re-check";;
  *)
    warn "Could not determine access (see details above)";;
esac
echo "$status"
exit "$rc"
