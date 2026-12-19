#!/usr/bin/env bash
# Minimal, safe reproducer for GKE Ambient metadata interception (IAP Error code 1200).
# Prints only HTTP status, whether x-goog-iap-generated-response is present, and the
# first short error line. Never prints access token bodies.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
source "$SCRIPT_DIR/lib.sh"

require_tools gcloud kubectl

echo "=== Cluster version ==="
gcloud container clusters describe "$CLUSTER_NAME" --region="$REGION" \
  --project="$PROJECT_ID" --format='value(currentMasterVersion,releaseChannel.channel)'

echo "=== Namespace ambient label ==="
kubectl get ns "$K8S_NAMESPACE" --show-labels

echo "=== GCPEgressPolicy excludeCIDRRanges ==="
kubectl get gcpegresspolicy "$EGRESS_POLICY_NAME" -n "$K8S_NAMESPACE" \
  -o jsonpath='{.spec.to.excludeCIDRRanges}{"\n"}' || echo "(missing)"

POD="$(runner_pod)"
if [ -z "$POD" ]; then
  die "no Ready runner Pod found in namespace $K8S_NAMESPACE"
fi

echo "=== Runner Pod / ServiceAccount ==="
kubectl get pod "$POD" -n "$K8S_NAMESPACE" \
  -o jsonpath='pod={.metadata.name} sa={.spec.serviceAccountName} redirection={.metadata.annotations.ambient\.networking\.gke\.io/redirection}{"\n"}'

echo "=== Metadata probe (169.254.169.254) ==="
OUT="$(kubectl exec -n "$K8S_NAMESPACE" "$POD" -- python -c '
import urllib.request, urllib.error
url = "http://169.254.169.254/computeMetadata/v1/project/project-id"
req = urllib.request.Request(url, headers={"Metadata-Flavor": "Google"})
try:
    with urllib.request.urlopen(req, timeout=5) as r:
        print(f"HTTP_STATUS={r.status}")
        print("IAP_HEADER=false")
        print("FIRST_LINE=ok")
except urllib.error.HTTPError as e:
    body = e.read().decode(errors="replace").splitlines()
    first = (body[0][:160] if body else "").replace("\r", "")
    iap = str(e.headers.get("x-goog-iap-generated-response", "")).lower() == "true"
    print(f"HTTP_STATUS={e.code}")
    print(f"IAP_HEADER={str(iap).lower()}")
    print(f"FIRST_LINE={first}")
except Exception as e:
    print("HTTP_STATUS=000")
    print("IAP_HEADER=false")
    print(f"FIRST_LINE={type(e).__name__}: {e}")
')"
echo "$OUT"

if echo "$OUT" | grep -q "IAP_HEADER=true"; then
  echo "FAIL: Ambient metadata bypass is broken; GKE metadata traffic is being intercepted by governed egress." >&2
  exit 1
fi
if echo "$OUT" | grep -q "HTTP_STATUS=200"; then
  echo "PASS: GKE metadata endpoint bypassed governed egress."
  exit 0
fi
echo "WARN: Unexpected metadata response (see output above)." >&2
exit 1
