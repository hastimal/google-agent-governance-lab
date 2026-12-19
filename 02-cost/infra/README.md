# 02-cost infrastructure: Agent Gateway + Secure Web Proxy + GKE

Reproducible scripts that provision, verify and tear down everything the **governed** mode of
the cost experiment needs:

```mermaid
flowchart LR
    A["GKE agent pod<br/>namespace cost-lab (ambient)"] --> E["GCPEgressPolicy<br/>(internal CIDRs excluded)"]
    E --> B["GCPBackend<br/>serviceUris = SWP"]
    B -->|"mTLS CONNECT tunnel"| S["Secure Web Proxy<br/>ports [443, 80] + ServerTlsPolicy"]
    S --> G["Self-managed Agent Gateway<br/>AuthzPolicy (L4 SNI allow)"]
    G --> P["TokenAggregationPolicy<br/>TokenBudgetPolicy (HOURLY pools)"]
    P -->|"within budget"| M["Gemini<br/>REGION-aiplatform(.mtls).googleapis.com"]
    P -. "pool exhausted: HTTP 429" .-> A
```

> [!WARNING]
> - **Billable resources.** These scripts create a small GKE Standard cluster (1 × e2-standard-2),
>   a Secure Web Proxy, and a DevOps-tier Private CA pool. Tear them down when you're done.
> - **Known platform blocker (live benchmark BLOCKED):** On GKE `1.37.3-gke.1094000` (Rapid,
>   Dataplane V2, Ambient Networking, Standard Workload Identity), requests to
>   `169.254.169.254/computeMetadata/v1/...` still return `HTTP 401` with
>   `x-goog-iap-generated-response: true` (IAP Error code 1200) even with `169.254.169.254/32`,
>   Service CIDR (`34.118.224.0/20`), Pod CIDR (`10.88.0.0/14`), actual node/VPC subnet
>   (`10.128.0.0/20`), SWP subnet (`10.10.0.0/20`), and proxy-only subnet (`10.10.16.0/23`) all
>   excluded, after a clean full-stack rebuild and clean Traffic Director xDS convergence. Vertex
>   egress itself works. Run `./repro_metadata_interception.sh` (or `VERIFY_METADATA_BYPASS=yes
>   ./verify_gateway.sh`) to reproduce; see
>   [`../docs/gke-ambient-metadata-interception-repro.md`](../docs/gke-ambient-metadata-interception-repro.md).
> - **Preview APIs.** Agent Gateway (`gcloud beta`) and Token Management (`gcloud alpha`) are in
>   Preview. In projects where `TokenAggregationPolicy` / `TokenBudgetPolicy` return
>   `NOT_FOUND: Method not found`, use `COST_LAB_ENFORCEMENT_MODE=lab` explicitly (see
>   [Enforcement modes](#enforcement-modes-cost_lab_enforcement_modenativelab)).

| Script | What it does |
|---|---|
| `setup_gateway.sh` | Creates everything in dependency order, including Workload Identity shared CA, SWP frontend mTLS prerequisites, SWP (`ports: [443, 80]`), Agent Gateway, and Agent Gateway `AuthzPolicy`. Idempotent; updates or replaces an older SWP missing mTLS/port 80. |
| `verify_gateway.sh` | Read-only checks across APIs, shared CA, Private CA, SWP cert, `TrustConfig`, `ServerTlsPolicy`, SWP `ports: [443, 80]`/mTLS, Agent Gateway `AuthzPolicy`, Ambient CRDs, and absence of dead Istio annotations. |
| `check_swp_connectivity.sh` | Optional live smoke check: deploys `plain-client` in the Ambient namespace and probes external HTTPS (`https://<VERTEX_ENDPOINT_HOST>/`) through SWP. Never prints credentials. |
| `build_and_push.sh` | Builds the `cost_lab` image (Cloud Build by default, or `BUILDER=docker`) and pushes it to Artifact Registry. |
| `run_governed.sh <scenario\|all>` | Applies the `cost-lab-runner` Deployment, waits until it's Ready, runs the benchmark **inside its Pod** with `kubectl exec` (scenario, enforcement mode, and `GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN` passed explicitly), collects results and prints status and verdict. |
| `check_token_policy_access.sh` | Read-only probe of the Preview Token Management API (gcloud, then REST). Prints `AVAILABLE` / `UNAVAILABLE_METHOD` / `PERMISSION_DENIED` / `ERROR` (exit 0/3/4/5). Never switches the mode. |
| `check_metadata_auth.sh` | Agent Identity runtime check on a temporary Deployment: Ready, `gke-workload-spiffe-credentials`, live annotations, `x509.credential-bundle.private-key.pem` + `<TRUST_DOMAIN>.spiffe-trust-bundle.pem`, SPIFFE SAN. The metadata token request is diagnostic only. Prints PASS/FAIL and never shows secrets; always cleaned up. |
| `collect_results.sh <scenario> [log]` | Extracts the JSON report from the captured `kubectl exec` output (default `.state/runner-<scenario>.log`) into `02-cost/results/<ts>_gke-<scenario>/`. |
| `teardown_gateway.sh` | Deletes **only** resources that the lab scripts created. Requires `CONFIRM_TEARDOWN=yes`. |

## Prerequisites
- `gcloud` (with the `alpha` and `beta` components), `kubectl`, and `envsubst` (part of
  `gettext`: `brew install gettext`).
- `gcloud auth login` with permission to create networks, GKE clusters, Network Services and
  Network Security resources, and to enable APIs.
- No credentials or API keys are read or written by these scripts.

## Configuration (environment variables)

| Variable | Default | Notes |
|---|---|---|
| `PROJECT_ID` | `gcloud config get-value project` | required |
| `REGION` | `us-central1` | must be a real region; token policies attach to a **regional** gateway |
| `NETWORK` | `cost-lab-vpc` | custom-mode VPC |
| `SUBNET` / `SUBNET_RANGE` | `cost-lab-subnet` / `10.10.0.0/20` | GKE + SWP subnet |
| `PROXY_SUBNET` / `PROXY_SUBNET_RANGE` | `cost-lab-proxy-only` / `10.10.16.0/23` | `REGIONAL_MANAGED_PROXY` subnet required by SWP |
| `CLUSTER_NAME` | `cost-lab-cluster` | GKE Standard (lab-safe shape below) |
| `SWP_NAME` / `SWP_POLICY_NAME` / `SWP_ADDRESS` | `cost-lab-swp` / `cost-lab-swp-policy` / `10.10.0.100` | Secure Web Proxy (`ports: [443, 80]`, `EXPLICIT_ROUTING_MODE`, standard `SUBNET`) |
| `SWP_CA_POOL` / `SWP_ROOT_CA` | `cost-lab-swp-ca-pool` / `cost-lab-swp-root-ca` | Private CA (DevOps tier) + Root CA for SWP TLS inspection & TrustConfig |
| `SWP_CERT_NAME` / `TRUST_CONFIG_NAME` | `cost-lab-swp-cert` / `cost-lab-swp-trust` | Certificate Manager server cert & `TrustConfig` for SWP frontend mTLS |
| `SERVER_TLS_POLICY_NAME` / `TLS_INSPECTION_POLICY_NAME` | `cost-lab-swp-server-tls` / `cost-lab-swp-tls-inspection` | Network Security `ServerTlsPolicy` & `TlsInspectionPolicy` attached to SWP |
| `GATEWAY_NAME` / `AUTHZ_POLICY_NAME` | `cost-governance-gateway` / `cost-lab-allow-vertex` | **self-managed** Agent Gateway + L4 `AuthzPolicy` attached to `agentGateways/${GATEWAY_NAME}` |
| `COST_LAB_IDENTITY_MODE` | `workload` | `workload` (default, supported Standard GKE Workload Identity / ADC) or `agent` (experimental Managed Agent Identity; currently unsupported with Ambient SWP preview) |
| `COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN` | `false` | `false` (Path B default: `<REGION>-aiplatform.googleapis.com`) or `true` (Path A: `<REGION>-aiplatform.mtls.googleapis.com`) |
| `AGG_POLICY_NAME` / `BUDGET_POLICY_NAME` | `cost-lab-aggregation` / `cost-lab-budget` | token policies |
| `K8S_NAMESPACE` / `K8S_SA` | `cost-lab` / `cost-lab-agent` | agent workload namespace (ambient) / identity |
| `SWP_BACKEND_NAME` | `cost-lab-swp-backend` | `GCPBackend` pointing at the SWP |
| `EGRESS_POLICY_NAME` | `cost-lab-egress` | `GCPEgressPolicy` using that backend |
| `EXTRA_EXCLUDE_CIDRS` | — | extra internal CIDRs (space-separated) to keep off the proxy |
| `MIN_GKE_VERSION` | `1.37.2-gke.1042000` | setup/verify **fail** below this version |
| `RELEASE_CHANNEL` | `rapid` | required; other channels count as incompatible |
| `CLUSTER_VERSION` | — | optional exact version pin at create time |
| `NODE_ZONE` / `MACHINE_TYPE` / `NUM_NODES` | `us-central1-a` / `e2-standard-2` / `1` | small, single-zone, to avoid quota issues |
| `DISK_TYPE` / `DISK_SIZE_GB` | `pd-standard` / `50` | node boot disk |
| `RECREATE_CLUSTER` / `REPLACE_WRONG_GATEWAY` | — | `yes` lets setup replace incompatible resources (see above) |
| `AGENT_GATEWAY_PROTOCOLS` | `MCP` | value of the gateway resource's `protocols` field. Checked against the **installed gcloud schema** before anything is created (see below) |
| `AR_REPO` / `IMAGE_NAME` / `IMAGE_TAG` | `cost-lab` / `cost-lab` / git short SHA | Artifact Registry image |
| `BUILDER` | `cloudbuild` | or `docker` |
| `COST_LAB_MODEL` / `COST_LAB_THINKING_LEVEL` | `gemini-3.8-flash` / `LOW` | set on the runner Deployment |
| `COST_LAB_ENFORCEMENT_MODE` | `native` | `native` or `lab` (see [Enforcement modes](#enforcement-modes-cost_lab_enforcement_modenativelab)) |
| `ATTRIBUTION_CONFIRMED` | — | **native only:** must be `yes` to run any scenario other than `normal` |
| `ASSUME_YES` | — | `yes` skips the confirmation prompt in setup |

## Primary workflow

```bash
cd 02-cost/infra
export PROJECT_ID=my-project            # REGION defaults to us-central1
./check_token_policy_access.sh          # AVAILABLE | UNAVAILABLE_METHOD | PERMISSION_DENIED | ERROR
```

**Native (authoritative Google path)**, when the Token Management Preview is available:
```bash
COST_LAB_ENFORCEMENT_MODE=native ./setup_gateway.sh
./verify_gateway.sh
./check_metadata_auth.sh                 # Agent Identity check (PASS required; metadata token is diagnostic)
./build_and_push.sh
COST_LAB_ENFORCEMENT_MODE=native ./run_governed.sh normal
# confirm attribution to cost-lab-normal (not Default), then:
ATTRIBUTION_CONFIRMED=yes COST_LAB_ENFORCEMENT_MODE=native ./run_governed.sh runaway
```

**Preview-blocked lab**, when check returns `UNAVAILABLE_METHOD`:
```bash
COST_LAB_ENFORCEMENT_MODE=lab ./setup_gateway.sh
COST_LAB_ENFORCEMENT_MODE=lab ./verify_gateway.sh
./check_metadata_auth.sh                 # Agent Identity check (PASS required; metadata token is diagnostic)
./build_and_push.sh
COST_LAB_ENFORCEMENT_MODE=lab ./run_governed.sh normal
COST_LAB_ENFORCEMENT_MODE=lab ./run_governed.sh repetitive
COST_LAB_ENFORCEMENT_MODE=lab ./run_governed.sh runaway
```

## Enforcement modes: `COST_LAB_ENFORCEMENT_MODE=native|lab`

| | `native` (default, authoritative) | `lab` (Preview API unavailable) |
|---|---|---|
| Network path | pod → ambient egress → SWP → self-managed Agent Gateway → Gemini | **same** |
| Token policies | `TokenAggregationPolicy` + `TokenBudgetPolicy` created; setup **fails** if they can't be | **not created**; setup prints a warning |
| Who blocks | Agent Gateway returns HTTP 429 | the in-workload `LabBudgetController` returns a synthetic 429-equivalent before the request is sent |
| `enforced_by` | `agent_gateway` | `lab_budget_controller` (never `agent_gateway`) |
| Console | `⛔ BLOCKED by Google Agent Gateway token policy (HTTP 429)` | `⛔ BLOCKED by LAB budget controller — not Google Agent Gateway token policy` |
| Token-group attribution | `cost-lab-<scenario>` groups; must be confirmed before non-`normal` runs | not claimed (`token_group` is empty); no confirmation step |
| `verify_gateway.sh` | token policies required | token policies `SKIPPED (Preview unavailable)`; gateway, SWP, ambient and WI must still pass |

- **No automatic fallback.** The mode is never switched for you. `check_token_policy_access.sh`
  only reports `AVAILABLE`, `UNAVAILABLE_METHOD`, `PERMISSION_DENIED` or `ERROR`, and records
  the result so runs can report `native_token_policy_available`.
- **How lab mode counts tokens.** The lab controller uses the scenario pools (normal 5,000 ·
  repetitive 5,000 · retry_loop 8,000 · runaway 5,000) and the **actual** Gemini
  `usage_metadata` (input + output + thinking). Before each request it checks the pool. Once
  the pool is exhausted, no further requests reach Gemini.
- **Gateway 429s in lab mode.** No native policy exists, so a 429 from the gateway is treated as
  a transient error, never as a budget block.
- **Output fields.** JSON and CSV outputs include `enforcement_mode`, `enforced_by`,
  `native_token_policy_available`, `budget_tokens`, `tokens_consumed`, `budget_remaining`,
  `blocked_by_budget`, `http_status`, `scenario`, `step`, and input/output/thinking/total tokens.

> [!IMPORTANT]
> **Research integrity:** lab-mode blocking must **never** be described as Agent Gateway
> token-budget enforcement. Use wording such as: *"The Agent Gateway networking path was
> validated, while token-budget enforcement was reproduced by the lab controller because the
> Preview Token Management API was unavailable to the project."*

**One-command setup**, including repairing an existing incompatible cluster or gateway:

```bash
ASSUME_YES=yes RECREATE_CLUSTER=yes REPLACE_WRONG_GATEWAY=yes ./setup_gateway.sh
```

| Flag | Effect |
|---|---|
| `ASSUME_YES=yes` | skip the "billable resources" prompt |
| `RECREATE_CLUSTER=yes` | if `CLUSTER_NAME` exists but is **incompatible**, delete it, wait until it's gone, recreate it with the lab configuration and reconnect kubectl. Without this flag setup **fails safely** and lists the problems. A compatible cluster is never touched. |
| `REPLACE_WRONG_GATEWAY=yes` | if `GATEWAY_NAME` exists but is googleManaged or not backed by `SWP_NAME`, delete its token policies and the gateway, then recreate all three. Without this flag setup fails safely. |

When you're done: `CONFIRM_TEARDOWN=yes ./teardown_gateway.sh`

## What `setup_gateway.sh` creates, in order
1. **APIs:** `compute`, `container`, `networkservices`, `networksecurity`, `certificatemanager`,
   `privateca`, `gkehub`, `trafficdirector`, `telemetry`, `serviceextensions`, `iap`,
   `modelarmor`, `aiplatform`, `agentregistry`, `logging`, `monitoring`, `artifactregistry`,
   `cloudbuild`, `iam`.
2. **VPC** `NETWORK`, standard workload subnet `SUBNET`, and proxy-only subnet `PROXY_SUBNET`.
3. **GKE cluster** `CLUSTER_NAME` (Standard, `us-central1`, `us-central1-a`, Rapid channel,
   1 × `e2-standard-2`, 50 GB `pd-standard`, Dataplane V2, `--enable-ambient-networking`,
   `--gateway-api=standard`, `--enable-fleet`, `--workload-pool=PROJECT_ID.svc.id.goog`).
4. **Workload Identity Pool shared CA:** checks
   `gcloud iam workload-identity-pools describe ${PROJECT_ID}.svc.id.goog --location=global` for
   `inlineCertificateIssuanceConfig.useDefaultSharedCa: true`; if missing or `false`, enables it
   idempotently with `gcloud iam workload-identity-pools update ... --use-default-shared-ca`.
5. **SWP frontend mTLS & TLS inspection prerequisites:**
   - **Private CA pool** `SWP_CA_POOL` (`--tier=devops`) + **Root CA** `SWP_ROOT_CA`, and grants
     `roles/privateca.certificateRequester` to `service-${PROJECT_NUMBER}@gcp-sa-networksecurity.iam.gserviceaccount.com`.
   - **Certificate Manager certificate** `SWP_CERT_NAME` (ephemeral keypair generated under
     git-ignored `infra/.build/` and deleted immediately after upload).
   - **Certificate Manager `TrustConfig`** `TRUST_CONFIG_NAME` containing the exported CA anchor
     (plus the cluster's `<TRUST_DOMAIN>.spiffe-trust-bundle.pem` when a runner Pod is already
     present).
   - **Network Security `ServerTlsPolicy`** `SERVER_TLS_POLICY_NAME` with `allowOpen: false`,
     `mtlsPolicy.clientValidationMode: ALLOW_INVALID_OR_MISSING_CLIENT_CERT`, and
     `clientValidationTrustConfig: projects/${PROJECT_NUMBER}/locations/${REGION}/trustConfigs/${TRUST_CONFIG_NAME}`.
   - **Network Security `TlsInspectionPolicy`** `TLS_INSPECTION_POLICY_NAME` referencing
     `caPools/${SWP_CA_POOL}`.
6. **SWP `GatewaySecurityPolicy`** `SWP_POLICY_NAME` referencing `tlsInspectionPolicy`
   (transport/TLS layer on SWP). The legacy `GatewaySecurityPolicyRule` `allow-gemini` is retained
   only for standalone SWP diagnostics—**it is not the Agent Gateway governance policy**.
7. **Secure Web Proxy** `SWP_NAME` (`SECURE_WEB_GATEWAY`, `EXPLICIT_ROUTING_MODE`,
   `ports: [443, 80]`, `certificateUrls`, `serverTlsPolicy`, `gatewaySecurityPolicy`, standard
   `SUBNET`). If an existing SWP lacks `certificateUrls`, `serverTlsPolicy`, or port `80`
   (immutable on existing SWP gateways), `setup_gateway.sh` updates or replaces it rather than
   skipping it.
8. **Self-managed Agent Gateway** `GATEWAY_NAME` (`selfManaged.resourceUris` → `SWP_NAME`,
   `protocols: [MCP]`).
9. **Agent Gateway L4 `AuthzPolicy`** `AUTHZ_POLICY_NAME` (`agent_gateway_authz_policy.yaml`),
   attached directly to
   `projects/${PROJECT_ID}/locations/${REGION}/agentGateways/${GATEWAY_NAME}` (`action: ALLOW`,
   `policyProfile: REQUEST_AUTHZ`, `networkRules` matching exact SNI `VERTEX_ENDPOINT_HOST`).
10. *(native only; skipped in lab mode)* **`TokenAggregationPolicy`** from
    `../policies/token_aggregation_policy.yaml`.
11. *(native only; skipped in lab mode)* **`TokenBudgetPolicy`** from
    `../policies/token_budget_policy.yaml`.
12. **Kubernetes** namespace (`networking.gke.io/dataplane-mode=ambient`, `lab=cost-lab`) and
    service account `cost-lab-agent`.
13. **`GCPBackend`** `SWP_BACKEND_NAME` pointing to `SWP_NAME`.
14. **`GCPEgressPolicy`** `EGRESS_POLICY_NAME` (`proxyRef` → `GCPBackend`) with
    `excludeCIDRRanges` containing:
    - `169.254.169.254/32` (**our explicit internal exclusion** kept for GKE metadata locality;
      not claimed as verbatim from Google's minimal Agent Gateway sample)
    - cluster Service CIDR, cluster Pod CIDR, `SUBNET_RANGE`, `PROXY_SUBNET_RANGE`, and any
      `EXTRA_EXCLUDE_CIDRS` (deduplicated).
15. **IAM bindings:** grants `roles/aiplatform.user` to both the Workload Identity principal
    (`svc.id.goog`) and the Agent Identity SPIFFE principal
    (`principal://agents.global.proj-${PROJECT_NUMBER}.system.id.goog/resources/container/projects/${PROJECT_NUMBER}/locations/${REGION}/clusters/${CLUSTER_NAME}/ns/${K8S_NAMESPACE}/sa/${K8S_SA}`). No API keys are used.

Rendered manifests go to `infra/.build/`. Resources the script actually **created** are
recorded in `infra/.state/created.txt`. Both directories are git-ignored.

**Idempotency:**
- Existing resources are detected with `describe` and skipped; pre-existing resources are never
  recorded in the state file.
- The SWP rule and both token policies use `import`, which is an upsert. Re-running setup
  re-applies the repo's policy files, so they stay the source of truth.

**On failure:** the script stops at the failing step and prints the line number. Fix the cause
and re-run; completed steps are skipped.

## Identity modes: `COST_LAB_IDENTITY_MODE=workload|agent`

- **`workload` (default, supported):** uses Standard GKE Workload Identity / ADC via
  `serviceAccountName: cost-lab-agent` and the existing `svc.id.goog` WIF IAM binding. All
  experimental `iam.gke.io/*` Agent Identity annotations are omitted from `runner_deployment.yaml`.
  This is the supported path for GKE Ambient → Secure Web Proxy preview.
- **`agent` (experimental, opt-in):** preserves the Managed Agent Identity configuration
  (`iam.gke.io/spiffe-identity-type: "agent-identity"`,
  `iam.gke.io/identity: "spiffe://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/*"`, and
  Path A/Path B `inject-podcertificates` handling). Selecting `COST_LAB_IDENTITY_MODE=agent`
  prints a prominent warning that Managed Agent Identity + Ambient SWP is currently unsupported
  in the preview environment.

### Observed Ambient + Managed Agent Identity Preview Blocker (not an application bug)

- Agent Identity Pods in Ambient timed out reaching GKE metadata (`169.254.169.254`).
- A fresh Agent Identity Ambient Pod remained stuck with `redirection=pending`.
- Ambient NRI/Envoy reported a NACK caused by `cost-lab-egress` generating duplicate filter chains
  with identical matcher `{}`.
- The issue persisted after restarting both the managed Ambient proxy and the NRI plugin.
- Standard Workload Identity (`COST_LAB_IDENTITY_MODE=workload`) avoids this unsupported preview
  combination while preserving Ambient networking, `GCPEgressPolicy`, `GCPBackend`, Secure Web
  Proxy, Agent Gateway, and the lab budget controller.

## Agent Identity and runtime-bound token modes (experimental `identity_mode=agent`)
Google's governed-egress documentation for Agent Gateway requires the workload to run with
**Agent Identity**. The pod templates of the runner Deployment and the metadata smoke Deployment both carry:

```yaml
iam.gke.io/spiffe-identity-type: "agent-identity"
iam.gke.io/identity: "spiffe://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/*"
iam.gke.io/inject-podcertificates: "true"
```

- **Why Agent Identity:** Agent Gateway governs agent traffic by workload identity, so outbound
  governed workloads must carry a SPIFFE Agent Identity.
- **No Istio sidecar annotations:** `traffic.sidecar.istio.io/excludeOutboundIPRanges` is a
  legacy Istio sidecar `iptables` annotation and is **not** used by GKE Ambient. It has been
  removed from all Ambient manifests, and `verify_gateway.sh` asserts it is absent.
- **Two documented runtime-bound-token paths (`COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN`):**
  - **Path B — Runtime-bound tokens disabled (default, `COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN=false`):**
    explicitly sets `GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=false` in `runner_deployment.yaml` and
    `run_governed.sh`. `google-auth` uses the normal regional Vertex AI endpoint
    (`${REGION}-aiplatform.googleapis.com`), and `agent_gateway_authz_policy.yaml` allows SNI
    `${REGION}-aiplatform.googleapis.com`. **Why Path B is the default:** it isolates and proves
    the Ambient → SWP frontend mTLS → Agent Gateway `AuthzPolicy` network path first without
    layering end-to-end client-cert mTLS to `*.mtls.googleapis.com` at the same time.
  - **Path A — Runtime-bound tokens enabled (`COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN=true`):**
    sets `GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=true`. With `inject-podcertificates: "true"` and
    `google-auth >= 2.61.0`, ADC requests certificate-bound access tokens and connects to
    `${REGION}-aiplatform.mtls.googleapis.com`; `setup_gateway.sh` and `verify_gateway.sh`
    automatically render and assert that `*.mtls.googleapis.com` SNI in `AuthzPolicy`.
- **Project number:** `<PROJECT_NUMBER>` is resolved at runtime with
  `gcloud projects describe` (or `PROJECT_NUMBER=`) and is never hard-coded. Setup, verify and
  `run_governed.sh` stop early if it can't be resolved.
- **Verification:** `verify_gateway.sh` checks that all three annotations are rendered into the
  runner Deployment's pod template with the expected SPIFFE identity.
- **Trust domain:** the project has no organization parent, so the trust domain is
  `agents.global.proj-<PROJECT_NUMBER>.system.id.goog`. For this lab that is
  `spiffe://agents.global.proj-160827117460.system.id.goog/*`.
- **Runtime check:** `./check_metadata_auth.sh` (or `VERIFY_METADATA_SMOKE=yes ./verify_gateway.sh`)
  creates a temporary **Deployment** with service account `cost-lab-agent` and the same
  annotations. It validates Agent Identity through workload configuration and the injected
  credentials, as Google's outbound setup does.

  **Hard requirements (FAIL if any is missing):**
  1. the Deployment becomes Ready;
  2. the Pod has the injected `gke-workload-spiffe-credentials` volume, and it is mounted;
  3. the **live** Pod carries `spiffe-identity-type=agent-identity`, the expected
     `iam.gke.io/identity` and `inject-podcertificates=true`;
  4. the GKE Agent Identity credential files in `/var/run/secrets/workload-spiffe-credentials`
     exist and are non-empty. There are **no** separate cert and key files:
     - `x509.credential-bundle.private-key.pem` holds the X.509 certificate chain **and** the
       Pod private key, combined;
     - `<TRUST_DOMAIN>.spiffe-trust-bundle.pem` holds the trust/root CA bundle.

     The script lists filenames with `ls -1` and checks existence and size with `test`.
     Contents are never printed.
  5. the SAN in the combined bundle contains
     `URI:spiffe://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/`. If the Pod has
     `openssl`, it runs `openssl x509 -in <bundle> -noout -ext subjectAltName` there. Otherwise
     the Pod emits **only the first CERTIFICATE block** (via `awk`) and local `openssl` parses
     it. Only the SAN is printed; the private-key block is never printed or copied out of the
     Pod.

  **Diagnostic only (never FAILs):** a direct metadata-server token request. It is reported as
  INFO/WARN because it is not required to prove the governed Agent Gateway egress path. The
  token body is discarded inside the Pod.

  Output is **PASS/FAIL**. Nothing sensitive is logged or saved, and the Deployment is always
  deleted.

## Runner Deployment
Google's Agent Gateway examples and Agent Registry's automatic registration are built around
**Deployment**-based agent workloads. With Agent Identity annotations, a Job still got metadata
connection resets. The governed benchmark therefore runs from `cost-lab-runner`:

- **Shape:** `apps/v1` Deployment, `replicas: 1`, `strategy: Recreate` (never two runners on
  one token pool), `serviceAccountName: cost-lab-agent`, the same image, the ambient namespace,
  and the Agent Identity annotations on the pod template.
- **Idle on start:** the container runs `sleep infinity`. The benchmark **never** runs on
  startup, only through `run_governed.sh` → `kubectl exec`.
- **Agent Registry:** the Deployment has the label `registry.gke.io/functional-type: "AGENT"`.
  An agent-card annotation is **intentionally omitted**. The runner exposes no A2A/HTTP endpoint
  for a card to describe, and the experiment must not depend on Preview registration behaviour.
- **Hardening:** `runAsNonRoot`, a read-only root filesystem with an `emptyDir` `/tmp`, and all
  capabilities dropped.
- **Network path** (unchanged): runner Pod → ambient networking → `GCPEgressPolicy` →
  `GCPBackend` → Secure Web Proxy → self-managed Agent Gateway → Gemini. Lab and native
  enforcement behave exactly as before.

## About the `protocols` field
- **Platform level:** Agent Gateway governs more than MCP, including general HTTP(S)/REST and
  gRPC agent traffic.
- **Resource schema:** the **self-managed `AgentGateway` resource schema** that this lab imports
  (`gcloud beta network-services agent-gateways import`) currently accepts only `MCP` and
  `PROTOCOL_UNSPECIFIED` in `protocols`. `REST` is rejected. The field is also marked
  *Deprecated* in the v1beta1 schema. The lab therefore uses `protocols: [MCP]`.
- **What it doesn't mean:** the cost-lab workload is **not** an MCP client. Its Gemini calls are
  ordinary HTTPS REST requests to `<REGION>-aiplatform.googleapis.com`. They are governed
  because they leave the pod through ambient egress → Secure Web Proxy → this gateway, not
  because of the `protocols` value.
- **Preflight validation:** before any gcloud mutation, `setup_gateway.sh` reads the allowed
  values from the installed gcloud schema
  (`<sdk_root>/lib/googlecloudsdk/schemas/networkservices/v1beta1/AgentGateway.yaml`) and fails
  fast if `AGENT_GATEWAY_PROTOCOLS` contains anything else. If that file can't be found, it
  falls back to `MCP PROTOCOL_UNSPECIFIED`. A future gcloud that adds values is picked up
  automatically. `GCLOUD_SDK_ROOT` overrides the SDK location.

## Token policy creation (gcloud alpha → REST v1alpha1 fallback)
Steps 7 and 8 use `infra/token_policy.py`, which `verify_gateway.sh` and
`teardown_gateway.sh` also use for `describe` and `delete`:

1. **Primary path:** the documented
   `gcloud alpha network-security token-{aggregation,budget}-policies import`.
2. **Fallback:** only if gcloud fails with a **CLI-surface** error (command group missing) or
   **`NOT_FOUND: Method not found`**. The rendered YAML is parsed with `yaml.safe_load`,
   checked for leftover placeholders, and sent as JSON to the documented REST endpoint
   `POST https://networksecurity.googleapis.com/v1alpha1/projects/P/locations/L/token{Aggregation,Budget}Policies?…PolicyId=NAME`.
   An existing policy (`409`) is updated with `PATCH …?updateMask=…`. The returned long-running
   operation is **polled until `done`** (10 min timeout). An operation that finishes with an
   `error` is a failure. The budget policy is only created after the aggregation policy's
   operation has completed.
3. **Failures are classified, and setup stops on any of them.** A failed import is never
   recorded as created or treated as success.

| Category | Typical signal | Exit | REST fallback? |
|---|---|---:|---|
| `cli_surface` | `Invalid choice`, command group not installed | 10 | yes |
| `method_unavailable` | `NOT_FOUND: Method not found` | 11 | yes |
| `iam` | `403` / `PERMISSION_DENIED` | 12 | no |
| `schema` | `400` / `INVALID_ARGUMENT`, unknown field, leftover placeholder | 13 | no |
| `other` | 5xx, network, operation timeout | 14 | no |

If **both** gcloud and REST report `Method not found`, setup prints an explicit diagnostic: the
token-management **Preview API is most likely not available for the project yet** (not
allowlisted, or not rolled out in the region), and the policy was **not** created. Request
Preview access or check the release notes, then re-run setup. Completed steps are skipped.

- Disable the fallback with `TOKEN_POLICY_REST_FALLBACK=no`.
- The helper needs PyYAML. It uses the repo `.venv` Python automatically if it exists;
  otherwise set `LAB_PYTHON=/path/to/python`.

## Teardown safety
- Without `CONFIRM_TEARDOWN=yes` the script refuses to run.
- A cluster or gateway that setup **recreated** (via `RECREATE_CLUSTER` or
  `REPLACE_WRONG_GATEWAY`) is recorded as lab-created, so teardown removes it. When a cluster
  is recreated, the Kubernetes entries in the state file are dropped, because those objects
  were deleted with the old cluster.
- It deletes **only** resources listed in `infra/.state/created.txt`, in reverse dependency
  order. Anything that already existed when you ran setup is left alone.
- The runner and smoke Deployments (labelled `lab=cost-lab`) are always removed. The
  Workload Identity IAM binding and the Artifact Registry repo are removed only if a lab script
  created them.
- Kubernetes resources (`GCPEgressPolicy`, then `GCPBackend`, then the namespace) are deleted
  only if they're in the state file **and** have the label `lab=cost-lab`.
- Failed deletions stay in the state file so a re-run can retry them.

## Governed egress path
The scripts wire the whole chain. Traffic from **pods in the `cost-lab` namespace** goes:
pod → ambient dataplane → `GCPEgressPolicy` → `GCPBackend` → Secure Web Proxy → self-managed
Agent Gateway (token policies) → Gemini.

- **Only pods in that namespace are governed.** `run_governed.sh` runs the benchmark inside the
  `cost-lab-runner` Deployment in `K8S_NAMESPACE` with `serviceAccountName: K8S_SA`, `COST_LAB_GATEWAY_MODE=regional_endpoint`
  and `COST_LAB_GATEWAY_REGION=<REGION>`. Running `python -m cost_lab` on your laptop goes
  straight to Google and is **not** governed.
- **Internal traffic stays off the proxy.** The GKE metadata server (`169.254.169.254/32`,
  required by Workload Identity) and the Service, Pod and VPC CIDRs are excluded, so
  in-cluster DNS, services and metadata traffic are unaffected. Add more ranges with
  `EXTRA_EXCLUDE_CIDRS` if you have peered networks.
- **Agent-to-Anywhere is default-deny.** The SWP rule only allows
  `<REGION>-aiplatform.googleapis.com`. Anything else (including the `global` endpoint) is
  denied and shows up as errors, not 429s.
- **The cluster must support GKE ambient networking** (Preview) for the namespace label and
  the `GCPBackend`/`GCPEgressPolicy` CRDs to take effect. If `kubectl apply` reports unknown
  kinds, the CRDs are missing, which means ambient networking isn't enabled for the cluster.
- **First run:** follow the checklist in `../policies/README.md` (section 6). The important
  check is that usage is attributed to the intended token group, **not `Default`**.

## Script-first workflow

```bash
export PROJECT_ID=my-project REGION=us-central1
02-cost/infra/setup_gateway.sh          # infra + egress + IAM (idempotent)
02-cost/infra/verify_gateway.sh         # must pass before any governed run
02-cost/infra/build_and_push.sh         # image -> Artifact Registry
02-cost/infra/run_governed.sh normal    # step 1 of the validation flow
```

### First governed validation flow (in this order)
1. **`run_governed.sh normal`**: the run should end `COMPLETED` within `pool-normal`.
2. **Confirm gateway traffic is visible** in the Agent Gateway / token-management telemetry
   (Cloud Logging and Monitoring) for the run's time window.
3. **Confirm attribution:** usage is charged to token group **`cost-lab-normal`** and
   `pool-normal`, **not `Default`**. If it shows up in `Default`, the token-group header is
   not reaching or matching the aggregation rule. Stop and fix that first.
4. **`ATTRIBUTION_CONFIRMED=yes run_governed.sh repetitive`**: expect `BLOCKED_BY_BUDGET`.
5. **`ATTRIBUTION_CONFIRMED=yes run_governed.sh runaway`**: expect `BLOCKED_BY_BUDGET`.

`run_governed.sh` refuses to run anything other than `normal` until
`ATTRIBUTION_CONFIRMED=yes` is set.

**What counts as budget enforcement:** only `final_status=blocked_by_budget` with
`enforced_by=agent_gateway` (HTTP 429). The script prints a verdict:

| Outcome | Verdict |
|---|---|
| `blocked_by_budget` + `agent_gateway` | **BUDGET ENFORCED** |
| `runaway_capped` | **NOT GOVERNED**: the lab safety cap was hit with no gateway 429 |
| `error` (403, connection errors, …) | Not enforcement. Check the SWP allow rule, authorization and IAM |
| `completed` (non-normal) | No block happened. Not enforcement |

Results: `02-cost/results/<UTC>_gke-<scenario>/` contains `summary.json`, `steps.csv`,
`steps.jsonl` and `runner.log` (git-ignored). The raw `kubectl exec` output is also kept in
`.state/runner-<scenario>.log`. Re-collect it at any time with `collect_results.sh <scenario>`.

## Container image
- `02-cost/Dockerfile` (build context: repository root) installs only
  `02-cost/requirements-runtime.txt` (google-genai, pydantic, pyyaml, python-dotenv), copies
  `shared/` and `02-cost/cost_lab|data|policies`, and runs as **non-root UID 10001**.
- `/.dockerignore` excludes `.env*`, credential and key files, `.git`, `.venv`, results and
  local state, so no secrets end up in the image.
- Runner hardening: see [Runner Deployment](#runner-deployment). A scenario is executed
  exactly once per `run_governed.sh` call and never retried automatically, because a retry
  would spend the token pool again.

## Manifests (`manifests/`)
| File | Resource |
|---|---|
| `tls_inspection_policy.yaml` | `tlsInspectionPolicies/${TLS_INSPECTION_POLICY_NAME}` → `caPools/${SWP_CA_POOL}` |
| `server_tls_policy.yaml` | `serverTlsPolicies/${SERVER_TLS_POLICY_NAME}` (`allowOpen: false`, `ALLOW_INVALID_OR_MISSING_CLIENT_CERT`, `TrustConfig`) |
| `swp_policy.yaml` | `gatewaySecurityPolicies/${SWP_POLICY_NAME}` (SWP TLS inspection transport policy) |
| `swp_rule_allow_gemini.yaml` | SWP infrastructure-only rule (retained for standalone SWP diagnostics; **not** Agent Gateway governance) |
| `swp_gateway.yaml` | Secure Web Proxy `gateways/${SWP_NAME}` (`ports: [443, 80]`, `certificateUrls`, `serverTlsPolicy`, standard `SUBNET`) |
| `agent_gateway.yaml` | Self-managed Agent Gateway (`protocols: [MCP]`, `selfManaged` → `SWP_NAME`) |
| `agent_gateway_authz_policy.yaml` | Authoritative L4 `AuthzPolicy` attached to `agentGateways/${GATEWAY_NAME}` allowing `${VERTEX_ENDPOINT_HOST}` SNI |
| `k8s_agent.yaml` | Namespace (ambient-enabled) and ServiceAccount |
| `swp_backend.yaml` | `GCPBackend` → regional Secure Web Proxy |
| `egress_policy.yaml` | `GCPEgressPolicy` → `GCPBackend`, with internal CIDRs (and explicit lab `169.254.169.254/32`) excluded |
| `runner_deployment.yaml` | `cost-lab-runner` Deployment: Agent Identity, `registry.gke.io/functional-type: AGENT`, explicit `GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN`, no Istio annotations |
| `metadata_smoke_deployment.yaml` | Temporary Agent Identity smoke Deployment used by `check_metadata_auth.sh` |
| `plain_client_deployment.yaml` | Temporary unannotated Ambient client Deployment used by `check_swp_connectivity.sh` |
| `../cloudbuild.yaml` | Cloud Build config for the image |

Templates use `${VAR}` placeholders. Only the lab's variables are substituted; the rest of your
environment is never expanded into them.

## Why SWP frontend mTLS fixed `UpstreamRemoteReset`

Live `gke-ambient-node-proxy-accesslog` telemetry revealed `error_details: UpstreamRemoteReset`
toward the internal `cost-lab-egress` tunnel listener while the Ambient proxy itself was healthy
(xDS connected to Traffic Director, listeners/secrets ACKed). Because GKE Ambient tunnels outbound
Pod connections to Secure Web Proxy over mTLS (`CONNECT`), an SWP created without
`certificateUrls`, `serverTlsPolicy`, and `ports: [443, 80]` immediately resets the upstream
tunnel. `setup_gateway.sh` and `verify_gateway.sh` now enforce all SWP mTLS prerequisites and
attach L4 SNI governance via `AuthzPolicy` on `agentGateways/${GATEWAY_NAME}`.

## Manual reference (troubleshooting only)
```bash
kubectl get namespace cost-lab --show-labels
kubectl -n cost-lab get gcpbackend,gcpegresspolicy -o yaml
gcloud beta  network-services agent-gateways describe "$GATEWAY_NAME" --location="$REGION"
gcloud       network-services gateways describe "$SWP_NAME" --location="$REGION"
gcloud alpha network-security token-aggregation-policies describe "$AGG_POLICY_NAME" --location="$REGION" --format=json
gcloud alpha network-security token-budget-policies describe "$BUDGET_POLICY_NAME" --location="$REGION" --format=json
gcloud alpha network-security token-budget-policies list --location="$REGION"
```
