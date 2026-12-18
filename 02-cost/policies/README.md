# Agent Gateway token-management setup for 02-cost

> [!WARNING]
> **Not yet validated end to end.** These policies follow the documented
> `TokenAggregationPolicy` and `TokenBudgetPolicy` schemas, but no governed run has been
> completed against a real Agent Gateway yet. Token management is a **Preview** feature
> (`gcloud alpha`). Check `gcloud alpha network-security token-aggregation-policies import --help`
> before importing.

The lab **never creates cloud resources**. Run these commands yourself after reviewing them.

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

## 4. Configure the client endpoint (`.env`)
Get the gateway's client-facing address from the `describe` output in step 0. Check the
current Agent Gateway docs for which field holds the address agents should call. Then set:

```bash
COST_LAB_GATEWAY_URL=https://YOUR-GATEWAY-ADDRESS
# optional; default shown
COST_LAB_TOKEN_GROUP_HEADER=x-cost-lab-token-group
# optional extra static headers (JSON)
# COST_LAB_GATEWAY_HEADERS={}
```

Mode B builds the same `google-genai` client as mode A, but with
`http_options.base_url = COST_LAB_GATEWAY_URL` and the headers above. If your gateway is
deployed as an HTTPS forward proxy instead, set `HTTPS_PROXY` for the governed run; `httpx`
picks it up automatically.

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
