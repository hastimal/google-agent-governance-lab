# GKE Ambient Metadata Interception — Root Cause & Resolution (IAP Error code 1200)

> Status: **RESOLVED (root cause identified and verified end-to-end)**.
> `GCPEgressPolicy.spec.to.excludeCIDRRanges` with `169.254.169.254/32` **does work** on GKE 1.37.
> The interception was caused by an **orphaned Traffic Director `EgressRouting` resource** left
> behind when an earlier cluster with the same name (`agent-governance-lab`) was deleted while
> `GCPEgressPolicy cost-lab/cost-lab-egress` still existed.

## Root Cause (Confirmed via `networkservices/v1alpha1/operations` & Ambient Access Logs)
1. An earlier cluster (`dpv2-1n-fhxj`) created `GCPEgressPolicy cost-lab/cost-lab-egress` before
   `169.254.169.254/32` was excluded, which provisioned:
   `projects/<PROJECT_ID>/locations/us-central1/egressRoutings/dpv2-1n-fhxj-cost-lab-cost-lab-egress-wvh11vfpr2pv`
   with `sources[0].workloadUri = //container.googleapis.com/projects/<PROJECT_NUMBER>/locations/us-central1/clusters/<CLUSTER_NAME>/k8s/namespaces/cost-lab`.
2. When that cluster was deleted without first deleting `GCPEgressPolicy`, GKE deleted its `Mesh`,
   `TcpRoute`, and `regionBackendService`, but **never deleted** the `EgressRouting` (`create: 1,
   update: 14, delete: 0`). Because `networkservices/v1alpha1/egressRoutings` is an allowlisted
   internal/alpha API (`NOT_FOUND: Method not found` for user credentials), only GKE's controller
   can remove it.
3. When the replacement cluster (`dpv2-1n-cxms`) reused the same cluster name and `cost-lab`
   namespace, Traffic Director attached **both** the orphaned `fhxj` and current `cxms`
   `EgressRouting` chains to `mesh:dpv2-1n-cxms-mesh`.
4. Live `gke-ambient-node-proxy-accesslog` proved:
   - `34.118.224.1:443` (K8s API) bypassed both policies directly.
   - `us-central1-aiplatform.googleapis.com:443` matched the current `cxms` tunnel.
   - `169.254.169.254:80` bypassed `cxms` (which excluded `169.254.169.254/32`) and then fell
     through into the orphaned `fhxj` tunnel, which routed it to SWP/IAP (`HTTP 401`,
     `x-goog-iap-generated-response: true`, Error code 1200).
   - Having two active `EgressRouting` filter chains on the mesh also triggered the Envoy
     `duplicate matcher is: {}` NACK on non-`cost-lab` Ambient pods.

## Resolution & Prevention
1. **Clean namespace recovery (no cluster recreation needed):** Deleted `cost-lab/cost-lab-egress`
   and deployed the Ambient egress stack (`GCPBackend`, `GCPEgressPolicy` with all 6 dynamically
   discovered internal CIDRs, and `cost-lab-runner`) in a fresh namespace (`cost-lab-clean`) not
   matched by the orphaned `fhxj` `workloadUri`.
2. **Verified live end-to-end:**
   - `169.254.169.254` project-id & token endpoints: **`HTTP 200`**, `IAP=None` (direct bypass in
     `gke-ambient-node-proxy-accesslog`).
   - `VERIFY_METADATA_BYPASS=yes COST_LAB_ENFORCEMENT_MODE=lab ./verify_gateway.sh`: **0 failures**.
   - `./check_swp_connectivity.sh`: **PASS**.
   - `run_governed.sh normal` and `run_governed.sh all` (`COST_LAB_IDENTITY_MODE=workload`,
     `COST_LAB_ENFORCEMENT_MODE=lab`): **PASS** end-to-end against `gemini-3.8-flash` via
     `aiplatform.googleapis.com` through SWP + Agent Gateway (`AuthzPolicy`).
3. **Permanent prevention in automation:** `setup_gateway.sh` (`cleanup_egress_before_cluster_delete`)
   now deletes `GCPEgressPolicy` and `GCPBackend` and waits before deleting a cluster under
   `RECREATE_CLUSTER=yes` so orphaned `EgressRouting` resources cannot recur.

---

## Original Environment & Historical Evidence
- **Project:** `<PROJECT_ID>` (project number `<PROJECT_NUMBER>`)
- **Region:** `us-central1`
- **Cluster:** `<CLUSTER_NAME>`
- **GKE version:** `1.37.3-gke.1094000` (Rapid channel)
- **Dataplane:** Dataplane V2 (`ADVANCED_DATAPATH`) + GKE Ambient Networking + Workload Identity (`<PROJECT_ID>.svc.id.goog`)
- **Identity mode tested:** Standard GKE Workload Identity (`COST_LAB_IDENTITY_MODE=workload`, `serviceAccountName: cost-lab-agent`, no `iam.gke.io/*` Agent Identity annotations)

## Resource Topology
```text
cost-lab-runner Pod (namespace: cost-lab, networking.gke.io/dataplane-mode=ambient)
  -> Ambient outbound interception
  -> GCPEgressPolicy (cost-lab-egress)
  -> GCPBackend (cost-lab-swp-backend)
  -> Secure Web Proxy (cost-lab-swp, ports [443, 80], ServerTlsPolicy, GatewaySecurityPolicy)
  -> Self-managed Agent Gateway (cost-governance-gateway)
  -> AuthzPolicy (cost-lab-allow-vertex, REQUEST_AUTHZ, ALLOW SNI us-central1-aiplatform.googleapis.com)
```

### Excluded CIDRs (`GCPEgressPolicy.spec.to.excludeCIDRRanges`)
All discovered live ranges are explicitly excluded:
- `169.254.169.254/32` (GKE metadata server)
- `34.118.224.0/20` (cluster Service CIDR)
- `10.88.0.0/14` (cluster Pod CIDR)
- `10.128.0.0/20` (GKE node/VPC `default` subnet)
- `10.10.0.0/20` (SWP subnet)
- `10.10.16.0/23` (SWP proxy-only subnet)

## Expected Behavior
- `https://us-central1-aiplatform.googleapis.com/` traverses governed egress (SWP / Agent Gateway).
- `http://169.254.169.254/computeMetadata/v1/...` bypasses governed egress and reaches the local GKE metadata server, returning `HTTP 200` for Workload Identity token and project requests.

## Actual Behavior
- `https://us-central1-aiplatform.googleapis.com/` **works** (`HTTP 404` from Vertex AI, `x-goog-iap-generated-response` absent).
- `http://169.254.169.254/computeMetadata/v1/project/project-id` returns:
  - `HTTP 401`
  - `x-goog-iap-generated-response: true`
  - `There was a problem with your request. Please reference https://cloud.google.com/iap/docs/faq#error_codes. Error code 1200`
- `http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token` returns the same `HTTP 401` / IAP Error code 1200.

## Reproduction Commands
```bash
cd 02-cost/infra
CLUSTER_NAME=<CLUSTER_NAME> ./repro_metadata_interception.sh
```

The script prints only cluster version, namespace ambient label, `GCPEgressPolicy` exclude ranges, runner ServiceAccount, HTTP status, `x-goog-iap-generated-response` presence, and the first short error line (never token bodies).

## Clean Full-Stack Rebuild Already Attempted
1. Deleted in dependency order: `GCPEgressPolicy` → `GCPBackend` → `AuthzPolicy` → `AgentGateway` → `SWP`.
2. Recreated in dependency order: `SWP` → `AgentGateway` → `AuthzPolicy` (`beta` track) → `GCPBackend` → `GCPEgressPolicy` (with all 6 dynamically discovered CIDRs above).
3. Verified Traffic Director / `gke-ambient-xdsagent` converged cleanly:
   - Old filter chain unsubscribed (`unsubscribe_count=1`).
   - New filter chain `egress-policy-chain-dpv2-1n-cxms-cost-lab-cost-lab-egress-wvh11vfpr2pv` pushed and ACKed cleanly (1 resource, no duplicate matcher NACK).
4. Re-probed `169.254.169.254`: still returned `HTTP 401` with `x-goog-iap-generated-response: true` and `Error code 1200`.

## In-Place GKE Upgrade Test (Did Not Resolve)
Upgraded control plane and `default-pool` in place from `1.37.3-gke.1094000` to `1.37.4-gke.1117000` (Rapid channel):

| Component | Before | After |
|---|---|---|
| Control plane | `1.37.3-gke.1094000` | `1.37.4-gke.1117000` |
| Node pool (`default-pool`) | `1.37.3-gke.1094000` | `1.37.4-gke.1117000` |
| `gke-ambient-nriplugin` | `1.37-gke.26` | `1.37-gke.26` |
| `gke-ambient-xdsagent` | `1.37-gke.26` | `1.37-gke.27` |
| `gke-ambient-proxy` | `csm_istio_proxy_20261103.00_p0` | `csm_istio_proxy_20261103.00_p0` |

**Post-upgrade metadata probe (`cost-lab-runner-744bfdc68f-n9zth`):**
- `PROJECT`: `HTTP 401`, `x-goog-iap-generated-response: true`, `Error code 1200`
- `TOKEN`: `HTTP 401`, `x-goog-iap-generated-response: true`, `Error code 1200`

Result: **The in-place upgrade to `1.37.4-gke.1117000` did NOT resolve the metadata interception issue.**

## Impact & Workaround Status
- **Impact:** Standard Workload Identity / ADC cannot obtain tokens inside the Ambient-enrolled governed workload, blocking live `02-cost` benchmark runs (`run_governed.sh normal` / `all`).
- **Workaround status:** None confirmed without bypassing Ambient egress or Workload Identity.
- **Note:** External Vertex egress itself works through SWP / Agent Gateway. Experimental Agent Identity configuration remains preserved behind `COST_LAB_IDENTITY_MODE=agent` and is unaffected by this document.
