# 02-cost infrastructure: Agent Gateway + Secure Web Proxy + GKE

Reproducible scripts that provision, verify and tear down everything the **governed** mode of
the cost experiment needs.

> [!WARNING]
> - **Billable resources.** These scripts create a GKE Autopilot cluster and a Secure Web Proxy.
>   Tear them down when you're done.
> - **Preview APIs.** Agent Gateway (`gcloud beta`) and token management (`gcloud alpha`) are in
>   Preview, and the scripts have **not yet been run end to end** against a real project.
>   Review the manifests before the first run.

| Script | What it does |
|---|---|
| `setup_gateway.sh` | Creates everything in dependency order. Idempotent: resources that already exist are skipped. |
| `verify_gateway.sh` | Read-only checks; exits non-zero if anything is missing or misconfigured. |
| `teardown_gateway.sh` | Deletes **only** resources that `setup_gateway.sh` created. Requires `CONFIRM_TEARDOWN=yes`. |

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
| `CLUSTER_NAME` | `cost-lab-cluster` | GKE Autopilot |
| `SWP_NAME` / `SWP_POLICY_NAME` / `SWP_ADDRESS` | `cost-lab-swp` / `cost-lab-swp-policy` / `10.10.0.100` | Secure Web Proxy |
| `GATEWAY_NAME` | `cost-governance-gateway` | **self-managed** Agent Gateway |
| `AGG_POLICY_NAME` / `BUDGET_POLICY_NAME` | `cost-lab-aggregation` / `cost-lab-budget` | token policies |
| `K8S_NAMESPACE` / `K8S_SA` | `cost-lab` / `cost-lab-agent` | agent workload identity |
| `ASSUME_YES` | — | `yes` skips the confirmation prompt in setup |

## Usage
```bash
export PROJECT_ID=my-project REGION=us-central1
02-cost/infra/setup_gateway.sh
02-cost/infra/verify_gateway.sh

# when finished
CONFIRM_TEARDOWN=yes 02-cost/infra/teardown_gateway.sh
```

## What `setup_gateway.sh` creates, in order
1. **APIs:** compute, container, networkservices, networksecurity, certificatemanager,
   aiplatform, agentregistry, logging, monitoring.
2. **VPC** `NETWORK`, subnet `SUBNET`, and proxy-only subnet `PROXY_SUBNET`.
3. **GKE Autopilot** cluster `CLUSTER_NAME` in that subnet, plus `get-credentials`.
4. **SWP security policy** with a single allow rule for `host() == '<REGION>-aiplatform.googleapis.com'`.
   All other egress stays denied.
5. **Secure Web Proxy** `SWP_NAME` (`SECURE_WEB_GATEWAY`, explicit routing, port 443).
6. **Self-managed Agent Gateway** `GATEWAY_NAME` with `selfManaged.resourceUris` pointing at
   the SWP. The script refuses to continue if a **googleManaged** gateway already uses that
   name, because token policies need a self-managed gateway.
7. **TokenAggregationPolicy** from `../policies/token_aggregation_policy.yaml`. It must exist
   before the budget policy.
8. **TokenBudgetPolicy** from `../policies/token_budget_policy.yaml`: four HOURLY pools,
   `dryRun: false`.
9. **Kubernetes** namespace and service account (labelled `lab=cost-lab`).

Rendered manifests go to `infra/.build/`. Resources the script actually **created** are
recorded in `infra/.state/created.txt`. Both directories are git-ignored.

**Idempotency:**
- Existing resources are detected with `describe` and skipped; pre-existing resources are never
  recorded in the state file.
- The SWP rule and both token policies use `import`, which is an upsert. Re-running setup
  re-applies the repo's policy files, so they stay the source of truth.

**On failure:** the script stops at the failing step and prints the line number. Fix the cause
and re-run; completed steps are skipped.

## Teardown safety
- Without `CONFIRM_TEARDOWN=yes` the script refuses to run.
- It deletes **only** resources listed in `infra/.state/created.txt`, in reverse dependency
  order. Anything that already existed when you ran setup is left alone.
- The Kubernetes namespace is deleted only if it has the label `lab=cost-lab`.
- Failed deletions stay in the state file so a re-run can retry them.

## GKE egress wiring (manual, deployment-specific)
For governance to apply, the agent's model traffic must actually go **through** the SWP and
Agent Gateway. The scripts create the infrastructure, but they **do not** automatically wire
GKE workload egress to it. That depends on your cluster networking (for example GKE ambient
networking egress policies, or an explicit proxy such as `HTTPS_PROXY=https://<SWP_ADDRESS>:443`
on the agent pod), and those APIs are in Preview. After wiring:
- **Agent-to-Anywhere is default-deny.** Only `<REGION>-aiplatform.googleapis.com` is allowed
  by the SWP rule. Other destinations are denied, which shows up as errors, not 429s.
- Use `COST_LAB_GATEWAY_MODE=regional_endpoint` and `COST_LAB_GATEWAY_REGION=<REGION>` so the
  client calls the regional endpoint, which matches the allow rule.
- Run the first governed live run checklist in `../policies/README.md` (section 6). The
  important check is that usage is attributed to the intended token group, **not `Default`**.

## Manifests (`manifests/`)
| File | Resource |
|---|---|
| `swp_policy.yaml` | `gatewaySecurityPolicies/${SWP_POLICY_NAME}` |
| `swp_rule_allow_gemini.yaml` | SWP rule allowing only the regional aiplatform host |
| `swp_gateway.yaml` | Secure Web Proxy `gateways/${SWP_NAME}` |
| `agent_gateway.yaml` | Self-managed Agent Gateway (`protocols` follows the documented sample; check it for model traffic) |
| `k8s_agent.yaml` | Namespace and ServiceAccount |

Templates use `${VAR}` placeholders. Only the lab's variables are substituted; the rest of your
environment is never expanded into them.

## Manual reference (troubleshooting only)
```bash
gcloud beta  network-services agent-gateways describe "$GATEWAY_NAME" --location="$REGION"
gcloud       network-services gateways describe "$SWP_NAME" --location="$REGION"
gcloud alpha network-security token-aggregation-policies describe "$AGG_POLICY_NAME" --location="$REGION" --format=json
gcloud alpha network-security token-budget-policies describe "$BUDGET_POLICY_NAME" --location="$REGION" --format=json
gcloud alpha network-security token-budget-policies list --location="$REGION"
```
