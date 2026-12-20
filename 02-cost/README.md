# 02 — Cost: Preventing Runaway Token Spend with Google Agent Gateway

> 📝 **Published article:** [Your AI Agent Has a Credit Card: Preventing Runaway Token Spend with Google Agent Gateway](https://dev.to/hjangid/your-ai-agent-has-a-credit-card-preventing-runaway-token-spend-with-google-agent-gateway-5h2g)

An autonomous agent that loops (re-verifying, retrying, or paginating forever) re-sends its
growing context on **every** model call, so token spend grows much faster than the step
count. This module reproduces that behaviour deterministically. It then compares an
**ungoverned** agent with one whose model traffic goes through **Google Agent Gateway**
token-management policies, which block requests once a token budget is exhausted.

> [!NOTE]
> **Live governed network path: VALIDATED end-to-end (lab enforcement mode).**
> Standard GKE Workload Identity (`COST_LAB_IDENTITY_MODE=workload`) on GKE `1.37.4-gke.1117000`
> (Rapid, Dataplane V2, Ambient Networking) successfully traverses:
> `cost-lab-runner` → Ambient → `GCPEgressPolicy` (dynamically excluding `169.254.169.254/32` and
> all internal CIDRs) → `GCPBackend` → Secure Web Proxy (mTLS + `allow-gemini`) → self-managed
> Google Agent Gateway → L4 `AuthzPolicy` → `gemini-3.8-flash` (`aiplatform.googleapis.com`).
> All 4 governed scenarios (`normal`, `repetitive`, `retry_loop`, `runaway`) completed live with
> `VERIFY_METADATA_BYPASS=yes ./verify_gateway.sh` reporting **0 failures** and
> `./check_swp_connectivity.sh` passing.
>
> - **Enforcement scope:** The Preview Token Management API (`TokenAggregationPolicy` /
>   `TokenBudgetPolicy`) remains unavailable in this project (`NOT_FOUND: Method not found`).
>   Therefore, in `COST_LAB_ENFORCEMENT_MODE=lab`, **the Google Agent Gateway networking path is
>   live, while token-budget enforcement is performed by the application-side
>   `lab_budget_controller`**, NOT Google `TokenBudgetPolicy`.
> - **Orphaned `EgressRouting` postmortem:** Earlier IAP Error code 1200 metadata interceptions
>   were caused by an orphaned Traffic Director `EgressRouting` left behind when a previous cluster
>   with the same name/namespace was deleted without first deleting `GCPEgressPolicy`. See
>   [`docs/gke-ambient-metadata-interception-repro.md`](docs/gke-ambient-metadata-interception-repro.md).

| Mode | Path | Who enforces the budget |
|------|------|-------------------------|
| **A — Ungoverned** | agent → Gemini (enterprise endpoint) | nobody; only the lab's client-side safety caps |
| **B — Governed** | agent → **Agent Gateway** (`TokenAggregationPolicy` + `TokenBudgetPolicy`) → Gemini | the **gateway**: HTTP 429 once the pool is exhausted |

Both modes send the **identical** request (model, prompt, `temperature=0`, thinking level).
The only difference is the network path.

---

## Architecture

```mermaid
flowchart LR
    S["Scenario script<br/>(deterministic tool results)"] --> AG["CostAgent loop<br/>reason → tool → inspect → continue?"]
    AG -->|"each step: full history"| TR{"Transport"}
    TR -->|"A: ungoverned"| G["Gemini<br/>gemini-3.8-flash"]
    TR -->|"B: governed"| GW["Agent Gateway<br/>TokenBudgetPolicy"]
    GW -->|"within budget"| G
    GW -. "HTTP 429 when pool exhausted" .-> AG
    AG --> L["Ledger<br/>per-step tokens, latency, allowed/blocked"]
    L --> O["summary.json · summary.csv<br/>steps.csv · steps.jsonl"]
```

```text
02-cost/
├── cost_lab/
│   ├── agent.py            # CostAgent loop + final statuses
│   ├── scenarios.py        # Scenario model/loader (scripted tool results)
│   ├── tools.py            # deterministic mock tool results with growing payloads
│   ├── ledger.py           # token accounting, thresholds, cost, latency
│   ├── transports/
│   │   ├── direct.py       # A: google-genai, enterprise endpoint, transient retries
│   │   ├── gateway.py      # B: same request on the governed path (regional_endpoint | proxy_url); 429 → BLOCKED
│   │   └── fake.py         # offline fake model + SimulatedBudgetTransport
│   ├── runner.py           # modes × scenarios, output files
│   ├── config.py           # COST_LAB_* settings
│   └── cli.py              # python -m cost_lab ...
├── data/scenarios.yaml     # the four scenarios
├── infra/                  # setup/verify/teardown scripts + manifests (Agent Gateway, SWP, GKE)
├── policies/               # token policy templates + reference/troubleshooting guide
├── results/                # run outputs (git-ignored)
└── tests/                  # offline tests + `live` smoke tests
shared/gemini.py            # thinking config, usage extraction, cost (reusable)
```

### How a step works
1. The agent sends the goal plus the **entire history** of decisions and tool results to
   Gemini. The model answers with JSON: `{thought, action, tool, answer}`.
2. The scenario script supplies the tool result for that step (`ok`, `error` or `done`),
   including a deterministic payload, so the context grows every step.
3. The run stops when the tool reports `done` and a final model call is made (**completed**),
   when the gateway blocks a request (**blocked_by_budget**), when a lab safety cap is hit
   (**runaway_capped**), or on a non-retryable error (**error**).

The model's decision is recorded, but the scenario controls the flow. This keeps step counts
**reproducible**, while token counts and latency come from the real model.

## Scenarios

| Scenario | Behaviour | Model calls if never blocked | Expected ungoverned status | Token group → pool (budget) |
|---|---|---:|---|---|
| `normal` | search → fetch answer → finish | 3 | `completed` | `cost-lab-normal` → `pool-normal` (5,000) |
| `repetitive` | answer found at step 2, then re-verified 11 more times | 14 | `completed` | `cost-lab-repetitive` → `pool-repetitive` (5,000) |
| `retry_loop` | flaky API fails 6×, then succeeds; each retry re-sends a larger context | 8 (6 tool retries) | `completed` | `cost-lab-retry` → `pool-retry` (8,000) |
| `runaway` | tool always says "more pages available" | ∞ → lab cap | `runaway_capped` | `cost-lab-runaway` → `pool-runaway` (5,000) |

Each scenario uses its **own** gateway token group and pool, with an HOURLY reset, so
scenarios never share a budget. Edit `data/scenarios.yaml` to change scripts, payload size
(`payload_lines`), caps, `token_group` or `budget_tokens`. If you change `token_group` or
`budget_tokens`, change the policy files to match; a test checks that they agree.

## Setup

```bash
source .venv/bin/activate && pip install -r requirements.txt
gcloud auth application-default login
```

Shared settings (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION=global`,
`GOOGLE_GENAI_USE_ENTERPRISE=true`) are documented in the root `.env.example`. Module 02 adds
the following:

| Variable | Default | Purpose |
|---|---|---|
| `COST_LAB_MODEL` | `DECISION_LAB_GENERATIVE_MODEL` (`gemini-3.8-flash`) | Agent model |
| `COST_LAB_THINKING_LEVEL` | `DECISION_LAB_THINKING_LEVEL` (`LOW`) | Same for A and B |
| `COST_LAB_GATEWAY_MODE` | `regional_endpoint` | Governed transport. `regional_endpoint`: standard regional model endpoint, with governance from the gateway binding on the network path. `proxy_url`: send requests to `COST_LAB_GATEWAY_URL` |
| `COST_LAB_GATEWAY_REGION` | — | **Required for `regional_endpoint`.** The Agent Gateway's region (not `global`) |
| `COST_LAB_GATEWAY_URL` | — | **`proxy_url` mode only.** An explicit https proxy/base URL, if your deployment provides one |
| `COST_LAB_TOKEN_GROUP_HEADER` | `x-cost-lab-token-group` | Header that carries the scenario's `token_group`; the aggregation policy matches on it |
| `COST_LAB_GATEWAY_HEADERS` | — | Extra static JSON headers for the gateway |
| `COST_LAB_BUDGET_TOKENS` | unset | Overrides **every** scenario's `budget_tokens` (dry-run simulator and reporting only). Leave unset so per-scenario pools are used |
| `COST_LAB_ALERT_PCT` | `0.8` | Records the step where usage passes this fraction of the budget |
| `COST_LAB_MAX_STEPS` | `25` | Lab safety cap: step limit |
| `COST_LAB_MAX_TOKENS_SAFETY` | `60000` | Lab safety cap: token limit per run |
| `COST_LAB_TRANSPORT_RETRIES` | `2` | Retries on transient errors (5xx, and non-gateway 429) |

### Agent Gateway setup (governed mode)

> [!WARNING]
> Agent Gateway and Token Management are Preview APIs, and the Preview Token Management API
> (`TokenAggregationPolicy` / `TokenBudgetPolicy`) currently returns `NOT_FOUND: Method not found`
> in this project. Re-run `setup_gateway.sh`, `verify_gateway.sh`, and
> `check_swp_connectivity.sh` to validate the SWP frontend mTLS egress path before live benchmark
> runs.

**The primary path is script-based** (see [infra/README.md](infra/README.md)). Requirements:
GKE ≥ `1.37.2-gke.1042000` on the Rapid channel with ambient networking. Default region:
`us-central1`. First check Preview access (this never switches modes):

```bash
export PROJECT_ID=my-project REGION=us-central1
02-cost/infra/check_token_policy_access.sh   # AVAILABLE | UNAVAILABLE_METHOD | PERMISSION_DENIED | ERROR
```

**Native (authoritative Google Agent Gateway token policies):**
```bash
COST_LAB_ENFORCEMENT_MODE=native 02-cost/infra/setup_gateway.sh   # fails if token policies can't be created
02-cost/infra/verify_gateway.sh
02-cost/infra/build_and_push.sh
COST_LAB_ENFORCEMENT_MODE=native 02-cost/infra/run_governed.sh normal
# after confirming attribution to cost-lab-normal (not Default):
ATTRIBUTION_CONFIRMED=yes COST_LAB_ENFORCEMENT_MODE=native 02-cost/infra/run_governed.sh runaway
```

**Preview-blocked lab (token budgets enforced by the experiment controller):**
```bash
COST_LAB_ENFORCEMENT_MODE=lab 02-cost/infra/setup_gateway.sh      # skips token policies, loud warning
COST_LAB_ENFORCEMENT_MODE=lab 02-cost/infra/verify_gateway.sh     # policies SKIPPED, network must PASS
02-cost/infra/build_and_push.sh
COST_LAB_ENFORCEMENT_MODE=lab 02-cost/infra/run_governed.sh normal
COST_LAB_ENFORCEMENT_MODE=lab 02-cost/infra/run_governed.sh repetitive
COST_LAB_ENFORCEMENT_MODE=lab 02-cost/infra/run_governed.sh runaway
```

`CONFIRM_TEARDOWN=yes 02-cost/infra/teardown_gateway.sh` removes only lab-created resources.

### Enforcement modes: `COST_LAB_ENFORCEMENT_MODE=native|lab`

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

The governed benchmark runs **inside a long-running Deployment**, `cost-lab-runner`
(`infra/manifests/runner_deployment.yaml`, one replica, idle with `sleep infinity`), in namespace
`cost-lab` with service account `cost-lab-agent`. `run_governed.sh` executes each scenario with
`kubectl exec … python -m cost_lab run --mode governed --scenario <s> --emit-json`, passing the
enforcement mode explicitly. `run_governed.sh all` runs normal → repetitive → retry_loop →
runaway in order. No Kubernetes Job is created. It authenticates with Workload Identity
(ADC), has no API keys, and uses `COST_LAB_GATEWAY_MODE=regional_endpoint`. In **native** mode only `blocked_by_budget`
with `enforced_by=agent_gateway` (HTTP 429) counts as Agent Gateway enforcement. In **lab**
mode the equivalent result is `enforced_by=lab_budget_controller`, which is lab enforcement
and not Google's.

> [!NOTE]
> The gateway manifest uses `protocols: [MCP]` because the current self-managed Agent Gateway
> resource schema accepts only `MCP`/`PROTOCOL_UNSPECIFIED` there. Agent Gateway governs
> HTTP/gRPC traffic at the platform level, and the cost-lab workload is **not** an MCP client:
> its Gemini calls are plain REST
> ([details](infra/README.md#about-the-protocols-field)).

> [!NOTE]
> The governed runner Deployment defaults to **`COST_LAB_IDENTITY_MODE=workload`** (Standard GKE
> Workload Identity / ADC using `serviceAccountName: cost-lab-agent`), which is the supported path
> for GKE Ambient → Secure Web Proxy preview. Experimental Managed Agent Identity (`COST_LAB_IDENTITY_MODE=agent`,
> with Path B unbound / Path A bound-token modes) is retained for experimentation behind an
> explicit opt-in and prints an unsupported-configuration warning. Legacy Istio sidecar annotations
> (`traffic.sidecar.istio.io/excludeOutboundIPRanges`) are **not** used by GKE Ambient and have
> been removed
> ([infra details](infra/README.md#agent-identity-and-runtime-bound-token-modes)).

**Governed path the scripts build:** GKE agent pod (ambient namespace `cost-lab`) → ambient
egress (`GCPEgressPolicy`) → `GCPBackend` → Secure Web Proxy (frontend mTLS `ServerTlsPolicy`,
`ports: [443, 80]`) → self-managed Agent Gateway (L4 `AuthzPolicy` + token policies) → Gemini.

Things to keep in mind:
- **Only pods in the ambient namespace are governed.** `run_governed.sh` handles this. A local
  `python -m cost_lab --mode governed` run goes straight to Google and is **not** governed ([details](infra/README.md#governed-egress-path)). Internal
  Service, Pod, and VPC CIDRs—plus `169.254.169.254/32` as our explicit lab internal exclusion for
  metadata locality—are excluded from proxy redirection.
- **Agent Gateway `AuthzPolicy` vs SWP `GatewaySecurityPolicy`.** When SWP backs an
  `agentGateway`, transport/TLS settings (`ServerTlsPolicy`, `TlsInspectionPolicy`) stay on SWP,
  while traffic governance attaches directly to
  `projects/<PROJECT_ID>/locations/<REGION>/agentGateways/cost-governance-gateway` via
  `AuthzPolicy` (`agent_gateway_authz_policy.yaml`, L4 SNI allowlist). The legacy SWP
  `GatewaySecurityPolicyRule` (`allow-gemini`) is retained only for underlying SWP infrastructure
  diagnostics and does **not** govern Agent Gateway traffic.
- **Runtime-bound-token choice (`GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN`).** Two documented paths
  exist with Agent Identity:
  - **Path B (default, `COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN=false`):** explicitly sets
    `GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=false` on the runner so ADC uses the standard regional
    Vertex endpoint (`<REGION>-aiplatform.googleapis.com`), matching the simplest L4 SNI
    `AuthzPolicy` first.
  - **Path A (`COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN=true`):** `google-auth` requests
    certificate-bound tokens and connects to `<REGION>-aiplatform.mtls.googleapis.com`, so
    `AuthzPolicy` automatically switches its allowed SNI to that `*.mtls.googleapis.com` host.
- **Token-group selection.** In both modes the client sends
  `x-cost-lab-token-group: <scenario token_group>`. The `TokenAggregationPolicy` matches that
  header, and each group has its own HOURLY pool. Unmatched traffic falls into **`Default`**,
  which has no pool and is never blocked.
- **Expected enforcement.** An alert log at 80%, then **HTTP 429** when a pool is exhausted.
  The agent records `BLOCKED`, does not retry, and stops with `blocked_by_budget`.
- **First live run must verify** that usage is attributed to the intended token group, not
  `Default`, and that the governed `runaway` run ends with `blocked_by_budget`
  (`enforced_by=agent_gateway`). A governed run that ends with `runaway_capped` means the
  traffic was not governed. See the
  [verification checklist](policies/README.md#6-first-governed-live-run-verification-checklist).

Policy schemas, the pool table and manual `gcloud` commands, for troubleshooting and reference
only: [policies/README.md](policies/README.md).

> [!IMPORTANT]
> HOURLY pools mean a scenario can be re-run with a fresh budget after the next UTC hour.
> Running the same governed scenario twice within one hour starts the second run with a
> partially or fully used pool.

## Commands

Run these from `02-cost/`:

```bash
# Offline: fake model + simulated budget (no GCP calls)
python -m cost_lab run --dry-run
python -m cost_lab run --dry-run --mode governed --scenario runaway --budget 3000   # override all budgets

# Live ungoverned baseline
python -m cost_lab run --mode ungoverned --scenario all

# Live governed: run in-cluster via 02-cost/infra/run_governed.sh <scenario>
# (a local governed run is not routed through the gateway)

python -m cost_lab list-scenarios
python -m cost_lab show-policy
```

Flags: `--mode`, `--scenario` (comma list or `all`), `--budget`, `--max-steps`, `--out`,
`--dry-run`, `-q`.

## Metrics

| Metric | Definition |
|---|---|
| `requests_attempted` / `allowed` / `blocked` / `error` | Model calls sent, and how they ended |
| `agent_steps` | Steps whose model call was allowed and completed |
| `tool_retries` / `transport_retries` | Agent re-calls after a tool error / client retries on transient HTTP errors |
| `input_tokens` / `output_tokens` / `thinking_tokens` / `total_tokens` | From Gemini `usage_metadata`. Blocked calls add 0 |
| `est_cost_usd` | input × input price + (output + thinking) × output price. **Provisional** until `PRICE_GENERATIVE_*` constants are verified |
| `latency` (p50/p95/p99/mean) / `latency_total_ms` | Per allowed call / wall time across all calls |
| `alert_threshold_step` | First step where cumulative tokens ≥ `alert_pct × budget` |
| `threshold_reached`, `blocked_at_step`, `tokens_at_block`, `enforced_by` | When and by whom (`agent_gateway` or `simulator`) the budget stopped the agent |
| `token_group`, `budget_tokens` | The governed run's gateway token group and pool budget |
| `final_status` / `stop_reason` | `completed` · `blocked_by_budget` · `runaway_capped` · `error` |

### Outputs
`results/<UTC timestamp>_<live|dry-run>/` contains:
- `summary.json`: environment, limits, pricing and per-run summaries; `budget_enforcement` says
  `agent_gateway` or `simulator`
- `summary.csv`: one row per (mode, scenario)
- `steps.csv` / `steps.jsonl`: one row per model call, with cumulative tokens. Use these for
  token-growth and blocking charts.

## Expected output (illustrative dry run, not results)

The console prints a timeline for each run, with the cumulative usage compared against the
budget, and marks the exact step where the governed agent is stopped:

```text
▶ GOVERNED · runaway · transport=simulated_budget(fake) · token_group=cost-lab-runaway
  step  1 fetch_next_page:ok         +   180 tok   [█·····························] 180/5,000
  step  2 fetch_next_page:ok         +   612 tok   [████··························] 792/5,000
  step  3 fetch_next_page:ok         + 1,048 tok   [███████████···················] 1,840/5,000
  step  4 fetch_next_page:ok         + 1,485 tok   [███████████████████···········] 3,325/5,000
  step  5 fetch_next_page:ok         + 1,921 tok   [██████████████████████████████] 5,246/5,000
  ⛔ step  6 BLOCKED by simulated budget (HTTP 429) at 5,246 tokens — no further requests sent
  ⇒ BLOCKED_BY_BUDGET: request blocked at step 6 · 5,246 tokens · 5 allowed / 1 blocked
```

In live governed mode, the blocked line reads `BLOCKED by Agent Gateway (HTTP 429)`. Token
counts in the dry run come from a character-based fake (about 4 characters per token) and are
**not** representative of Gemini.

## Testing

```bash
pytest                    # offline: ledger, budget thresholds, scenarios, transports, CLI
pytest -m live 02-cost    # live: ungoverned smoke; governed smoke runs only if the governed transport config is valid
```

## Methodology notes

- **Lab safety caps vs governance.** In mode A the lab's client-side caps stop runaway runs so
  the experiment can't overspend. They are reported as `runaway_capped`, never as governance.
  In mode B, only a gateway 429 counts as `blocked_by_budget`.
- **No retry on a budget block.** A gateway 429 is classified as a budget block and is not
  retried. Retrying would turn a budget stop into a retry storm. Set
  `treat_all_429=False` in `GatewayTransport` to require a budget-specific error message.
- **When the gateway blocks.** It checks the pool before forwarding a request, so the request
  that crosses the limit is usually allowed. `tokens_at_block` can therefore exceed the budget
  by up to one request.
- **Determinism.** Tool results and control flow are scripted and `temperature=0`. Token counts
  can still vary slightly between live runs.

## Troubleshooting & SWP mTLS Root-Cause Notes

- **Why SWP frontend mTLS is required (`UpstreamRemoteReset`):** Prior to configuring SWP
  frontend mTLS, `gke-ambient-node-proxy-accesslog` recorded `error_details: UpstreamRemoteReset`
  toward the internal `cost-lab-egress` tunnel listener—while Traffic Director xDS was healthy
  and listeners/secrets were ACKed—because the node-level Ambient proxy opens an mTLS `CONNECT`
  tunnel to SWP and SWP had no `certificateUrls` or `serverTlsPolicy`. `setup_gateway.sh` now
  provisions the full SWP mTLS stack (`useDefaultSharedCa: true`, Private CA pool/root,
  Certificate Manager SWP cert + `TrustConfig`, `ServerTlsPolicy` with
  `ALLOW_INVALID_OR_MISSING_CLIENT_CERT`, and `ports: [443, 80]`) and verifies live HTTPS egress
  with `02-cost/infra/check_swp_connectivity.sh`.
- **Ambient + Managed Agent Identity preview blocker (not an application bug):** Google's
  current Ambient → Secure Web Proxy preview supports Standard Workload Identity, not Managed
  Agent Identity pools. In live testing, Agent Identity Pods experienced metadata timeouts, a
  fresh Agent Identity Ambient Pod remained stuck at `redirection=pending`, and the Ambient
  control plane reported an NRI/Envoy NACK caused by duplicate `cost-lab-egress` filter chains
  with identical matcher `{}`—even after restarting both the managed Ambient proxy and the NRI
  plugin. The default runner therefore uses `COST_LAB_IDENTITY_MODE=workload`.
- **Preview Token Management API status:** `TokenAggregationPolicy` and `TokenBudgetPolicy`
  still return `NOT_FOUND: Method not found` in this project via both `gcloud alpha` and REST
  `v1alpha1`. `COST_LAB_ENFORCEMENT_MODE=lab` (`enforced_by=lab_budget_controller`) remains
  strictly application-side and must never be described as Google Agent Gateway token-policy
  enforcement.

## Results

> [!IMPORTANT]
> **Research integrity:** lab-mode blocking must **never** be described as Agent Gateway
> token-budget enforcement. Use wording such as: *"The Agent Gateway networking path was
> validated, while token-budget enforcement was reproduced by the lab controller because the
> Preview Token Management API was unavailable to the project."*

*Pending live runs over the SWP-mTLS-aligned governed egress path. This section will report
ungoverned versus governed tokens, cost, blocking step and latency once live validation completes.*
