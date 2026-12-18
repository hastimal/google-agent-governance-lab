# Agent Gateway token-management setup for 02-cost

The governed mode (B) needs a **self-managed Agent Gateway** with a
`TokenAggregationPolicy` and a `TokenBudgetPolicy`. The lab **never creates cloud resources
itself**. Run the commands below yourself after reviewing them.

> [!WARNING]
> Token management policies are a **Preview** feature. The YAML files here are templates:
> check field names against the current Agent Gateway docs before you import them. Limits:
> - The gateway must be self-managed (backed by Secure Web Proxy) and in the same project/location.
> - Each project can have one aggregation policy and one budget policy.
> - These policies can't be combined with Model Armor on the same gateway.

## 1. Fill in the templates
Replace `PROJECT_ID`, `LOCATION` and `GATEWAY_NAME` in both YAML files. Keep `maxTokens` for
`cost-lab-pool` equal to `COST_LAB_BUDGET_TOKENS` so the client's reports line up with what
the gateway enforces.

## 2. Import the policies
```bash
gcloud alpha network-security token-aggregation-policies import cost-lab-aggregation \
  --location=LOCATION --project=PROJECT_ID --source=02-cost/policies/token_aggregation_policy.yaml

gcloud alpha network-security token-budget-policies import cost-lab-budget \
  --location=LOCATION --project=PROJECT_ID --source=02-cost/policies/token_budget_policy.yaml

gcloud alpha network-security token-budget-policies describe cost-lab-budget \
  --location=LOCATION --project=PROJECT_ID --format=json
```

## 3. Point the governed client at the gateway (`.env`)
```bash
COST_LAB_GATEWAY_URL=https://YOUR-GATEWAY-ENDPOINT
COST_LAB_GATEWAY_HEADERS={"x-agent-id": "cost-lab-agent"}
COST_LAB_BUDGET_TOKENS=5000
```
Mode B builds the same `google-genai` client as mode A, but with
`http_options.base_url = COST_LAB_GATEWAY_URL` and the headers above. If your gateway works as
an HTTPS forward proxy instead, set `HTTPS_PROXY` for the governed run; `httpx` picks it up
automatically.

## 4. Budget pool semantics (important for reproducibility)
- **Shared pool.** The pool belongs to the token group, not to a single run. One governed
  runaway run can exhaust it, and later runs are then blocked from their first request until
  `resetPeriod` passes.
- **Isolating each scenario.** To measure scenarios separately, run one governed scenario per
  reset window, use a separate pool/token group per scenario, or raise `maxTokens` and lower
  it again between runs.
- **When blocking happens.** Enforcement happens *before* a request is forwarded. The request
  that crosses the limit is usually allowed, because its size is unknown until it completes,
  so the reported `tokens_at_block` can be slightly above `maxTokens`.
- **Testing without blocking.** `dryRun: true` sends alerts only (Cloud Logging and Monitoring)
  with no 429, which is useful for checking token aggregation first.
