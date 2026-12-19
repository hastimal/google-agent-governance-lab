# 02-cost infrastructure: Agent Gateway + Secure Web Proxy + GKE

Reproducible scripts that provision, verify and tear down everything the **governed** mode of
the cost experiment needs:

```mermaid
flowchart LR
    A["GKE agent pod<br/>namespace cost-lab (ambient)"] --> E["GCPEgressPolicy<br/>(internal CIDRs excluded)"]
    E --> B["GCPBackend<br/>serviceUris = SWP"]
    B --> S["Secure Web Proxy<br/>allow: REGION-aiplatform only"]
    S --> G["Self-managed Agent Gateway"]
    G --> P["TokenAggregationPolicy<br/>TokenBudgetPolicy (HOURLY pools)"]
    P -->|"within budget"| M["Gemini<br/>REGION-aiplatform.googleapis.com"]
    P -. "pool exhausted: HTTP 429" .-> A
```

> [!WARNING]
> - **Billable resources.** These scripts create a small GKE Standard cluster (1 × e2-standard-2) and a Secure Web Proxy.
>   Tear them down when you're done.
> - **Known Platform Blocker.** Infrastructure setup, Agent Identity injection, SPIFFE credential
>   material, and Ambient egress configuration all **PASS** on a real GKE `1.37.3-gke.1094000`
>   Rapid cluster, while governed Gemini execution is **BLOCKED** by a reproducible GKE Ambient
>   metadata-server connection reset (`169.254.169.254` returns `Connection reset by peer` /
>   `HTTP 000` only for Ambient-enrolled workloads). Native Google token-management policies also
>   remain unavailable (`NOT_FOUND: Method not found`) in this project. See
>   [Known Platform Blocker](#known-platform-blocker) below.

| Script | What it does |
|---|---|
| `setup_gateway.sh` | Creates everything in dependency order. Idempotent: resources that already exist are skipped. |
| `verify_gateway.sh` | Read-only checks; exits non-zero if anything is missing or misconfigured. |
| `build_and_push.sh` | Builds the `cost_lab` image (Cloud Build by default, or `BUILDER=docker`) and pushes it to Artifact Registry. |
| `run_governed.sh <scenario\|all>` | Applies the `cost-lab-runner` Deployment, waits until it's Ready, runs the benchmark **inside its Pod** with `kubectl exec` (scenario and mode passed explicitly), collects results and prints status and verdict. `all` runs the four scenarios in order. No Job is created. |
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
| `SWP_NAME` / `SWP_POLICY_NAME` / `SWP_ADDRESS` | `cost-lab-swp` / `cost-lab-swp-policy` / `10.10.0.100` | Secure Web Proxy |
| `GATEWAY_NAME` | `cost-governance-gateway` | **self-managed** Agent Gateway |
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
1. **APIs:** compute, container, networkservices, networksecurity, certificatemanager,
   aiplatform, agentregistry, logging, monitoring.
2. **VPC** `NETWORK`, subnet `SUBNET`, and proxy-only subnet `PROXY_SUBNET`.
3. **GKE cluster** `CLUSTER_NAME`.
   - **If it doesn't exist**, setup creates a deliberately small Standard cluster:
     - `us-central1`, with nodes in `us-central1-a` only (`--node-locations`)
     - Rapid channel
     - 1 × `e2-standard-2`, `pd-standard` 50 GB disk
     - Dataplane V2, **ambient networking** (`--enable-ambient-networking`), Gateway API
       (standard), Fleet, and Workload Identity (`PROJECT_ID.svc.id.goog`)
   - **If it exists**, setup validates:
     - version ≥ `MIN_GKE_VERSION`
     - Rapid channel
     - Dataplane V2 (`ADVANCED_DATAPATH`)
     - Workload Identity pool
     - ambient networking, checked by whether the `GCPBackend` and `GCPEgressPolicy` CRDs are
       served, because there is no reliable `describe` field for it
   - **If it's incompatible**, setup fails, or recreates it with `RECREATE_CLUSTER=yes`.
   - **After create or recreate**, all checks run again. If the Rapid default version is below
     the minimum, set `CLUSTER_VERSION=...`.
4. **SWP security policy** with a single allow rule for `host() == '<REGION>-aiplatform.googleapis.com'`.
   All other egress stays denied.
5. **Secure Web Proxy** `SWP_NAME` (`SECURE_WEB_GATEWAY`, explicit routing, port 443).
6. **Self-managed Agent Gateway** `GATEWAY_NAME` with `selfManaged.resourceUris` pointing at
   the SWP and `protocols: [MCP]` (see [About the `protocols` field](#about-the-protocols-field)). The script refuses to continue if a **googleManaged** gateway already uses that
   name, because token policies need a self-managed gateway.
7. *(native only; skipped in lab mode)* **TokenAggregationPolicy** from `../policies/token_aggregation_policy.yaml`. It must exist
   before the budget policy.
8. *(native only; skipped in lab mode)* **TokenBudgetPolicy** from `../policies/token_budget_policy.yaml`: four HOURLY pools,
   `dryRun: false`.
9. **Kubernetes** namespace (labels `lab=cost-lab` and
   `networking.gke.io/dataplane-mode=ambient`) and service account.
10. **Ambient CRD check:** setup stops unless the cluster serves `GCPBackend` and
    `GCPEgressPolicy` (`networking.gke.io`). Then it creates **`GCPBackend`** `SWP_BACKEND_NAME` in the agent namespace, with
    `serviceUris: //networkservices.googleapis.com/projects/PROJECT_ID/locations/REGION/gateways/SWP_NAME`.
    The script stops if the SWP doesn't exist yet.
11. **`GCPEgressPolicy`** `EGRESS_POLICY_NAME` with `proxyRef` set to that `GCPBackend`.
    `excludeCIDRRanges` is filled in automatically with:
    - **`169.254.169.254/32`, the GKE metadata server (always).** Workload Identity Federation
      for GKE on Dataplane V2 requires it to bypass governed external egress. Without this
      exclusion, ADC token requests from the pod are redirected to the SWP and fail with
      `Connection reset by peer`.
    - the cluster **Service CIDR** (`gcloud container clusters describe --format='value(servicesIpv4Cidr)'`)
    - the cluster Pod CIDR
    - `SUBNET_RANGE` and `PROXY_SUBNET_RANGE`
    - any `EXTRA_EXCLUDE_CIDRS`

    Each CIDR is validated and duplicates are removed.
12. **Workload Identity:** grants `roles/aiplatform.user` to the principal for
    `ns/cost-lab/sa/cost-lab-agent`, so the pod authenticates with ADC. No API keys are used.

Rendered manifests go to `infra/.build/`. Resources the script actually **created** are
recorded in `infra/.state/created.txt`. Both directories are git-ignored.

**Idempotency:**
- Existing resources are detected with `describe` and skipped; pre-existing resources are never
  recorded in the state file.
- The SWP rule and both token policies use `import`, which is an upsert. Re-running setup
  re-applies the repo's policy files, so they stay the source of truth.

**On failure:** the script stops at the failing step and prints the line number. Fix the cause
and re-run; completed steps are skipped.

## Agent Identity for the governed workload
Google's governed-egress documentation for Agent Gateway requires the workload to run with
**Agent Identity**. The pod templates of the runner Deployment and the metadata smoke Deployment both carry:

```yaml
iam.gke.io/spiffe-identity-type: "agent-identity"
iam.gke.io/identity: "spiffe://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/*"
iam.gke.io/inject-podcertificates: "true"
```

- **Why Agent Identity:** Agent Gateway governs agent traffic by workload identity, so outbound
  governed workloads must carry a SPIFFE Agent Identity.
- **Why `inject-podcertificates: "true"`:** the cost-lab workload calls Google Cloud APIs
  (Gemini on `aiplatform.googleapis.com`) **directly**, using metadata-server tokens through
  ADC. In that case Google's docs require pod certificates to be injected.
- **Project number:** `<PROJECT_NUMBER>` is resolved at runtime with
  `gcloud projects describe` (or `PROJECT_NUMBER=`) and is never hard-coded. Setup, verify and
  `run_governed.sh` stop early if it can't be resolved.
- **Current Ambient metadata blocker:** `169.254.169.254/32` is excluded in `GCPEgressPolicy`
  (and `traffic.sidecar.istio.io/excludeOutboundIPRanges` is kept on the pod template), and
  Agent Identity + SPIFFE credential injection passes validation, yet direct requests to
  `169.254.169.254` from Ambient-enrolled Pods still fail with `Connection reset by peer`
  (`HTTP 000`)—even when `GCPEgressPolicy` is temporarily deleted. See
  [Known Platform Blocker](#known-platform-blocker).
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
| `swp_policy.yaml` | `gatewaySecurityPolicies/${SWP_POLICY_NAME}` |
| `swp_rule_allow_gemini.yaml` | SWP rule allowing only the regional aiplatform host |
| `swp_gateway.yaml` | Secure Web Proxy `gateways/${SWP_NAME}` |
| `agent_gateway.yaml` | Self-managed Agent Gateway (`protocols` follows the documented sample; check it for model traffic) |
| `k8s_agent.yaml` | Namespace (ambient-enabled) and ServiceAccount |
| `swp_backend.yaml` | `GCPBackend` → regional Secure Web Proxy |
| `egress_policy.yaml` | `GCPEgressPolicy` → `GCPBackend`, with internal CIDRs excluded |
| `runner_deployment.yaml` | `cost-lab-runner` Deployment: Agent Identity, `registry.gke.io/functional-type: AGENT`, idle `sleep infinity` |
| `metadata_smoke_deployment.yaml` | Temporary smoke Deployment used by `check_metadata_auth.sh` |
| `../cloudbuild.yaml` | Cloud Build config for the image |

Templates use `${VAR}` placeholders. Only the lab's variables are substituted; the rest of your
environment is never expanded into them.

## Known Platform Blocker

Live cluster isolation verified the infrastructure and narrowed the remaining failure to a
platform-level interaction between GKE Ambient Networking and GKE Metadata Server:

- **Infrastructure setup:** PASS
- **Agent Identity injection:** PASS
- **SPIFFE credential material:** PASS (`x509.credential-bundle.private-key.pem` and trust bundle valid)
- **Ambient egress configuration:** PASS (`cost-lab-egress` → `cost-lab-swp-backend` → `cost-lab-swp` → `cost-governance-gateway` restored and verified)
- **Governed Gemini execution:** BLOCKED
- **Root symptom:** GKE metadata-server (`169.254.169.254`) connection reset (`curl: (56) Recv failure: Connection reset by peer`, `HTTP 000`) **only** for Ambient-enrolled workloads (`cost-lab` namespace).
- **Non-Ambient control:** Pod outside the Ambient namespace receives **HTTP 200** from `http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token`.
- **Ambient minimal reproduction:** Minimal Deployment in `cost-lab` with the documented Agent Identity annotations receives **HTTP 000 / connection reset**.
- **`GCPEgressPolicy` isolation:** Temporarily deleting `GCPEgressPolicy` (`cost-lab-egress`) did **not** change the behavior, proving the failure is not caused by `GCPEgressPolicy`, `GCPBackend`, Secure Web Proxy, Agent Gateway, the Python application, or Job vs Deployment workload shape. (`cost-lab-egress` and the full Ambient egress chain were restored.)
- **Token policy API:** Native Google Token Management Preview API remains unavailable in this project (`NOT_FOUND: Method not found`).
- **Lab enforcement & credentials:** `COST_LAB_ENFORCEMENT_MODE=lab` remains application-side (`enforced_by=lab_budget_controller`) and must never be described as Google Agent Gateway token-policy enforcement. Static credentials or API keys are intentionally not used to bypass Agent Identity.

### Support Reproduction

- **Cluster:** GKE `1.37.3-gke.1094000`, `Rapid` channel (`us-central1`)
- **Features:** Dataplane V2 enabled, Ambient Networking enabled, Workload Identity enabled
- **Auth client:** `google-auth 2.63.7`
- **Project number:** `160827117460` (no organization parent → project-level trust domain)
- **Trust domain:** `agents.global.proj-160827117460.system.id.goog`
- **Minimal Deployment Pod annotations (in Ambient namespace `networking.gke.io/dataplane-mode=ambient`):**
  ```yaml
  iam.gke.io/spiffe-identity-type: "agent-identity"
  iam.gke.io/identity: "spiffe://agents.global.proj-160827117460.system.id.goog/*"
  iam.gke.io/inject-podcertificates: "true"
  ```
- **Working non-Ambient control:**
  `curl -sS -o /dev/null -w "HTTP %{http_code}\n" -H "Metadata-Flavor: Google" http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token` → `HTTP 200`
- **Failing Ambient metadata request (with or without `GCPEgressPolicy`):**
  same `curl` command inside the Ambient namespace → `curl: (56) Recv failure: Connection reset by peer` (`HTTP 000`)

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
