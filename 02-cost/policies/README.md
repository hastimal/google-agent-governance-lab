# Agent Gateway token-management setup for 02-cost

> [!WARNING]
> **Not yet validated end to end.** These policies follow the documented
> `TokenAggregationPolicy` and `TokenBudgetPolicy` schemas, but no governed run has been
> completed against a real Agent Gateway yet. Token management is a **Preview** feature
> (`gcloud alpha`). Check `gcloud alpha network-security token-aggregation-policies import --help`
> before importing.

> [!TIP]
> **Use the scripts for setup:** `02-cost/infra/setup_gateway.sh` creates the gateway and imports
> both policies in the correct order. See [../infra/README.md](../infra/README.md). The manual
> commands below are kept for **troubleshooting and reference**.

## 0. Prerequisite: a regional self-managed Agent Gateway
- Token management policies attach **only** to a **regional, self-managed** Agent Gateway
  (backed by Secure Web Proxy). Google-managed gateways are not supported.
- The policies must be in the **same project and region** as the gateway.
- Each project can have **one** `TokenAggregationPolicy` and **one** `TokenBudgetPolicy`.
- These policies can't be used together with Model Armor on the same gateway.
- `REGION` below is the **gateway's** region (e.g. `us-central1`). It is not the Gemini
  `GOOGLE_CLOUD_LOCATION` (`global`), which mode A still uses.

```bash
gcloud network-services agent-gateways list --location=REGION --project=PROJECT_ID
gcloud network-services agent-gateways describe GATEWAY_NAME --location=REGION --project=PROJECT_ID
```

## 1. Fill in the templates
In both YAML files, replace `PROJECT_ID`, `REGION` and `GATEWAY_NAME` in the target resource:
`//networkservices.googleapis.com/projects/PROJECT_ID/locations/REGION/agentGateways/GATEWAY_NAME`

## 2. Create the policies: aggregation FIRST, then budget
The budget pools reference token groups that the aggregation policy defines, so create the
aggregation policy first.

```bash
# 2a. TokenAggregationPolicy: header -> token group
gcloud alpha network-security token-aggregation-policies import cost-lab-aggregation \
  --source=02-cost/policies/token_aggregation_policy.yaml \
  --location=REGION --project=PROJECT_ID

# 2b. TokenBudgetPolicy: one HOURLY pool per token group, enforced (dryRun: false)
gcloud alpha network-security token-budget-policies import cost-lab-budget \
  --source=02-cost/policies/token_budget_policy.yaml \
  --location=REGION --project=PROJECT_ID

# 2c. Verify
gcloud alpha network-security token-aggregation-policies describe cost-lab-aggregation \
  --location=REGION --project=PROJECT_ID --format=json
gcloud alpha network-security token-budget-policies describe cost-lab-budget \
  --location=REGION --project=PROJECT_ID --format=json
gcloud alpha network-security token-budget-policies list --location=REGION --project=PROJECT_ID
```

`import` replaces the whole resource, including the entire `tokenPools` list. Always
re-import the complete file.

If gcloud reports `NOT_FOUND: Method not found`, the documented REST endpoint
`https://networksecurity.googleapis.com/v1alpha1/projects/PROJECT_ID/locations/REGION/tokenAggregationPolicies`
(and `.../tokenBudgetPolicies`) is the alternative. `02-cost/infra/token_policy.py` automates
that fallback, including polling the long-running operation. See
[../infra/README.md](../infra/README.md#token-policy-creation-gcloud-alpha--rest-v1alpha1-fallback).

## 3. Token groups and pools (one per scenario)

| Scenario | `token_group` (header value) | Pool | `maxTokens` | Reset |
|---|---|---|---:|---|
| `normal` | `cost-lab-normal` | `pool-normal` | 5,000 | HOURLY |
| `repetitive` | `cost-lab-repetitive` | `pool-repetitive` | 5,000 | HOURLY |
| `retry_loop` | `cost-lab-retry` | `pool-retry` | 8,000 | HOURLY |
| `runaway` | `cost-lab-runaway` | `pool-runaway` | 5,000 | HOURLY |

How a token group is chosen:
1. Each scenario in `data/scenarios.yaml` has a `token_group` and a `budget_tokens`.
2. In governed mode the client adds the header
   `x-cost-lab-token-group: <token_group>`. The header name comes from
   `COST_LAB_TOKEN_GROUP_HEADER`, and any extra `COST_LAB_GATEWAY_HEADERS` are merged in.
3. The aggregation policy matches `match.to.destination.headers[].headerField` and `value`,
   and assigns the request to that token group. The first matching rule wins; unmatched
   traffic goes to `Default`, which has no pool and is therefore not budget-limited.
4. The budget policy's pool whose `tokenGroupMemberships` contains that group is charged and
   enforced.

If you change a group name, budget or header, update **all three**: `data/scenarios.yaml`,
both policy YAML files, and `.env`. The scenario loader rejects duplicate token groups.

## 4. Configure the governed transport (`.env`)

The lab does **not** assume a particular gateway URL shape. Choose the mode that matches your
deployment:

| `COST_LAB_GATEWAY_MODE` | Client request goes to | Use when |
|---|---|---|
| `regional_endpoint` **(default)** | The standard regional enterprise model endpoint in `COST_LAB_GATEWAY_REGION` (normal `google-genai` client, no custom base URL) | The Agent Gateway binding applies governance on the network path from the agent's environment, for example an agent runtime or VPC whose egress goes through the gateway |
| `proxy_url` | `COST_LAB_GATEWAY_URL`, set as `http_options.base_url` | Your deployment gives you an explicit proxy/base URL for the gateway |

```bash
# regional_endpoint (default)
COST_LAB_GATEWAY_MODE=regional_endpoint
COST_LAB_GATEWAY_REGION=us-central1        # the Agent Gateway's region; "global" is rejected

# proxy_url: only if you actually have a proxy/base URL
# COST_LAB_GATEWAY_MODE=proxy_url
# COST_LAB_GATEWAY_URL=https://...          # https only

# both modes
COST_LAB_TOKEN_GROUP_HEADER=x-cost-lab-token-group   # default
# COST_LAB_GATEWAY_HEADERS={}                       # optional extra static headers
```

The configuration is checked before any client is built: unknown mode, missing region,
`global` region, missing or non-https URL, and a URL set while in `regional_endpoint` mode are
all rejected. `python -m cost_lab run --mode governed` exits with a clear error instead of
silently running ungoverned.

**Where to get the values.** Find the gateway and its region with
`gcloud network-services agent-gateways list/describe`. The lab does **not** read or hard-code
any particular field from the `describe` output. Which address, if any, agents should target
depends on your gateway deployment; check the current Agent Gateway documentation for your
setup. If your gateway works as an HTTPS forward proxy, you can also set `HTTPS_PROXY` for the
governed run (`httpx` honours it) and keep `regional_endpoint`.

> [!IMPORTANT]
> **`regional_endpoint` only enforces when the traffic actually passes through the gateway.**
> A run from a laptop that goes straight to the public regional endpoint is *not* governed. The
> client can't detect this, so the first live run must prove it (see section 6).

### Agent-to-Anywhere gateways: authorization is default-deny
If your Agent Gateway is deployed in **Agent-to-Anywhere** (egress) mode, outbound traffic is
**denied by default**. You need an authorization policy that allows the agent's identity to
reach the Gemini model endpoint (for example the regional `aiplatform.googleapis.com` host).
Without it, governed requests fail before token policies apply, typically with a 403 or a
connection error rather than a 429. The lab records these as `error`, not `blocked_by_budget`.

### How the token-group header is used
The client adds `x-cost-lab-token-group: <scenario token_group>` to **every** governed request
in **both** modes. The `TokenAggregationPolicy` rule
`match.to.destination.headers[].headerField = x-cost-lab-token-group` assigns the request to
that token group, and the pool for that group is charged. If the header doesn't reach the
gateway's policy check, or doesn't match, the request falls into **`Default`**, which has no
budget pool. Usage is then counted but never blocked.

## 5. Expected enforcement behaviour
- **Within budget:** the request is forwarded to Gemini normally.
- **At `alertThreshold` (80%):** the gateway writes a token-management alert log. Traffic is
  still allowed.
- **Pool exhausted (`dryRun: false`):** the gateway returns **HTTP 429 Too Many Requests** and
  the request never reaches the model. `GatewayTransport` records this as `BLOCKED`
  (`enforced_by=agent_gateway`), does **not** retry, and the agent stops with
  `blocked_by_budget`.
- **The request that crosses the limit:** enforcement happens before forwarding, so that
  request is usually allowed and `tokens_at_block` can exceed `maxTokens` by up to one request.
- **Reset:** HOURLY pools reset at the top of each UTC hour. To run the same scenario again in
  the same hour, wait for the reset or raise `maxTokens` and re-import.
- **Testing without blocking:** set `dryRun: true` to get alert logs only (no 429). This is
  useful for checking token aggregation before you enable enforcement.

## 6. First governed live run: verification checklist
Do not treat the governed experiment as validated until all of these hold:
1. **Routing:** the gateway's token-management telemetry or logs show requests from the run.
2. **Attribution:** usage is attributed to the intended token group (e.g. `cost-lab-normal`)
   and its pool, **not `Default`**. If it lands in `Default`, check that the header reaches the
   gateway and matches the aggregation rule exactly.
3. **Alert:** a token-management alert log appears when a pool passes 80%.
4. **Enforcement:** the governed `runaway` (or `repetitive`) run ends with
   `blocked_by_budget` and `enforced_by=agent_gateway` (HTTP 429). A run that ends with
   `runaway_capped` in governed mode means traffic was **not** governed.
5. **Isolation:** the other scenarios' pools were not charged by that run.
