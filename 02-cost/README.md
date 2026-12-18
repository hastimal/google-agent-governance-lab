# 02 — Cost: Preventing Runaway Token Spend with Google Agent Gateway

> **Article (in progress):** *Your AI Agent Has a Credit Card: Preventing Runaway Token Spend
> with Google Agent Gateway*

An autonomous agent that loops (re-verifying, retrying, or paginating forever) re-sends its
growing context on **every** model call, so token spend grows much faster than the step
count. This module reproduces that behaviour deterministically. It then compares an
**ungoverned** agent with one whose model traffic goes through **Google Agent Gateway**
token-management policies, which block requests once a token budget is exhausted.

> [!NOTE]
> **Status:** the implementation and offline tests are complete. **No live benchmark
> conclusions yet.** Results and findings will be added after live runs against a configured
> Agent Gateway.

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
│   │   ├── gateway.py      # B: same request via Agent Gateway; 429 → BLOCKED (no retry)
│   │   └── fake.py         # offline fake model + SimulatedBudgetTransport
│   ├── runner.py           # modes × scenarios, output files
│   ├── config.py           # COST_LAB_* settings
│   └── cli.py              # python -m cost_lab ...
├── data/scenarios.yaml     # the four scenarios
├── policies/               # Agent Gateway policy templates + setup guide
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

| Scenario | Behaviour | Model calls if never blocked | Expected ungoverned status |
|---|---|---:|---|
| `normal` | search → fetch answer → finish | 3 | `completed` |
| `repetitive` | answer found at step 2, then re-verified 11 more times | 14 | `completed` |
| `retry_loop` | flaky API fails 6×, then succeeds; each retry re-sends a larger context | 8 (6 tool retries) | `completed` |
| `runaway` | tool always says "more pages available" | ∞ → lab cap | `runaway_capped` |

Edit `data/scenarios.yaml` to change scripts, payload size (`payload_lines`) or caps.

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
| `COST_LAB_GATEWAY_URL` | — | **Required for live governed mode.** Self-managed Agent Gateway endpoint |
| `COST_LAB_GATEWAY_HEADERS` | — | JSON headers for token-group matching, e.g. `{"x-agent-id": "cost-lab-agent"}` |
| `COST_LAB_BUDGET_TOKENS` | `5000` | Must equal the gateway pool's `maxTokens`. Used for reporting and the dry-run simulator; the client never enforces it in live mode |
| `COST_LAB_ALERT_PCT` | `0.8` | Records the step where usage passes this fraction of the budget |
| `COST_LAB_MAX_STEPS` | `25` | Lab safety cap: step limit |
| `COST_LAB_MAX_TOKENS_SAFETY` | `60000` | Lab safety cap: token limit per run |
| `COST_LAB_TRANSPORT_RETRIES` | `2` | Retries on transient errors (5xx, and non-gateway 429) |

**Gateway provisioning** (self-managed gateway, policy import, budget pool semantics) is
covered in **[policies/README.md](policies/README.md)**. The lab never creates cloud resources.

> [!IMPORTANT]
> A gateway budget pool is **shared and resets on a schedule** (e.g. `DAILY`). A governed
> `runaway` run can exhaust the pool for every later run until the reset. To measure scenarios
> independently, use one scenario per reset window or a separate pool per scenario. See
> [policies/README.md](policies/README.md#4-budget-pool-semantics-important-for-reproducibility).

## Commands

Run these from `02-cost/`:

```bash
# Offline: fake model + simulated budget (no GCP calls)
python -m cost_lab run --dry-run
python -m cost_lab run --dry-run --mode governed --scenario runaway --budget 3000

# Live ungoverned baseline
python -m cost_lab run --mode ungoverned --scenario all

# Live governed (requires COST_LAB_GATEWAY_URL and imported policies)
python -m cost_lab run --mode governed --scenario runaway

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
▶ GOVERNED · runaway · transport=simulated_budget(fake)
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
pytest -m live 02-cost    # live: ungoverned smoke; governed smoke runs only if COST_LAB_GATEWAY_URL is set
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

## Results

*Pending live runs. This section will report ungoverned versus governed tokens, cost, blocking
step and latency once the gateway benchmark has been run.*
