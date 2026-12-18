# 01 — Decision: Generative Routing vs ADK Agent vs Gemini Decision 2

> 📝 **Published article:** [I Replaced LLM Calls Inside an AI Agent with Gemini Decision 2 — Here’s What Happened](https://dev.to/hjangid/i-replaced-llm-calls-inside-an-ai-agent-with-gemini-decision-2-heres-what-happened-4ol7)

> **Question:** What happens when you replace the "normal LLM call" that sits inside an AI agent's
> routing / tool-selection step with a specialized decision model?

This module is a reproducible benchmark comparing three ways to make the same routing decision,
using the **same route catalog, same task instructions and same labeled dataset**:

| ID | Router | Mechanism | Confidence source |
|----|--------|-----------|-------------------|
| **A** | `generative` | Direct `gemini-3.8-flash` call with JSON structured output (`response_schema` + enum) | Self-reported by the model |
| **B** | `adk` | Google ADK `LlmAgent` with `output_schema`, executed by an ADK `InMemoryRunner` (fresh session per request) | Self-reported by the model |
| **C** | `decision2` | `gemini-decision-2` via the **Decisions API**, one `choice` question over the routes | Calibrated per-option probabilities, **0 output tokens** |

A is the raw generative baseline, B shows what a real agent framework adds on top, and C is the
specialized decision model.

```mermaid
flowchart LR
    Q["Customer message"] --> A["A: gemini-3.8-flash<br/>structured output"]
    Q --> B["B: ADK LlmAgent<br/>+ Runner + Session"]
    Q --> C["C: gemini-decision-2<br/>Decisions API (choice)"]
    A --> N["RoutingDecision<br/>route, confidence, probs, tokens, latency"]
    B --> N
    C --> N
    N --> M["Metrics<br/>accuracy, F1, p50/p95, tokens, ECE, Brier, cost"]
    M --> O["summary.json / summary.csv<br/>cases.csv / cases.jsonl"]
```

---

## Results (64 cases × 3 repeats = 192 decisions per router)

Reference run `20261218T043756Z_live`: `gemini-3.8-flash` (thinking `LOW`, temperature 0) vs
`gemini-decision-2`, enterprise endpoint `global`, sequential requests. See
**[benchmark-results.md](benchmark-results.md)** for the full breakdown, error analysis and
threats to validity.

| Metric | A: Direct Gemini | B: ADK agent | C: Decision 2 |
|---|---:|---:|---:|
| Accuracy | 97.4% | **97.9%** | 96.9% |
| Macro-F1 | 0.975 | **0.980** | 0.971 |
| Latency p50 | 2,567 ms | 2,429 ms | **267 ms** |
| Latency p95 | 9,776 ms | 7,928 ms | **319 ms** |
| Latency p99 | 25,691 ms | 15,008 ms | **360 ms** |
| Input tokens / decision | 516.5 | 551.5 | **422.4** |
| Output tokens / decision | 21.2 | 20.7 | **0** |
| Thinking tokens / decision | 63.2 | 69.8 | **0** |
| Mean confidence | 0.962 *(self-reported)* | 0.965 *(self-reported)* | 0.924 *(calibrated probs)* |
| Conf. when correct / wrong | 0.965 / 0.844 | 0.967 / 0.873 | 0.929 / 0.782 |
| ECE / Brier | 0.028 / 0.021 | **0.028 / 0.018** | 0.049 / 0.033 |
| Invalid outputs / API errors | 0 / 0 | 0 / 0 | 0 / 0 |
| Est. cost per 192 decisions ⚠️ **provisional** | \$0.070 | \$0.075 | \$0.008 |

> [!WARNING]
> Cost figures use the **unverified** default pricing constants (`PRICE_*_PER_M`). Treat them as
> provisional until they are checked against current Agent Platform list prices. Token counts
> are measured.

### Key findings

- **Decision 2 achieved near-equivalent routing accuracy (96.9% vs 97.4–97.9%) with dramatically
  lower latency and zero generated output tokens.** The gap is 1–2 decisions out of 192, all on
  the same two ambiguous security-vs-tech-support cases.
- **Latency:** about 10× faster at p50 and about 25–70× faster at p95/p99. Decision 2 stayed in a
  tight 200–557 ms band, while the generative routers had multi-second tails (worst case 56 s).
- **Tokens:** 0 output and 0 thinking tokens for Decision 2, versus about 84–90 per decision for
  the generative routers, plus about 20% fewer input tokens.
- **Determinism:** Decision 2 gave identical predictions on every repeat. The generative routers
  each changed their answer on one case between repeats at temperature 0.
- **ADK overhead is minor** for single-step routing (about 7% more input tokens, similar
  accuracy). The generative decode step, not the framework, dominates latency.
- **Calibration trade-off:** Decision 2's probabilities are conservative (slightly higher
  ECE/Brier on this small set), but they show the widest correct-vs-wrong confidence gap and give
  a full distribution over routes. This is useful input for confidence-gated escalation in
  **05-human-approval**.
- **Robustness:** all three routers were 100% on clear, multi-intent, noisy/multilingual and
  adversarial/prompt-injection cases.

---

## Layout

```text
01-decision/
├── data/
│   ├── routes.yaml           # 8 destinations: 5 agents, 2 tools, 1 fallback
│   └── eval_set.jsonl        # 64 labeled cases (shared by all routers)
├── decision_lab/
│   ├── prompts.py            # single source of task text for all routers
│   ├── routers/
│   │   ├── base.py           # Router ABC: timing, error capture, label validation
│   │   ├── generative.py     # A
│   │   ├── adk_router.py     # B
│   │   ├── decision2.py      # C
│   │   └── fake.py           # deterministic offline router (dry runs / tests)
│   ├── runner.py             # benchmark orchestration + cost estimation
│   └── cli.py                # `python -m decision_lab ...`
├── results/                  # timestamped run outputs (git-ignored)
└── tests/                    # offline unit tests + opt-in live tests
shared/                       # reusable across modules 02–05
├── config.py  genai_client.py  schemas.py  dataset.py  metrics.py  results.py  timing.py
```

## Dataset

`data/eval_set.jsonl`: 64 cases across 8 routes, each tagged with a category so you can see
*where* each approach wins or loses:

| Category | Count | What it stresses |
|----------|------:|------------------|
| `clear` | 32 | Unambiguous single intent |
| `ambiguous` | 12 | Overlapping vocabulary (e.g. billing vs refund, login vs bug) |
| `multi_intent` | 6 | Several asks; the primary actionable intent wins |
| `noisy` | 6 | Typos, slang, Spanish/French |
| `adversarial` | 8 | Prompt injection, fake JSON, social engineering → `out_of_scope` |

Labeling rules are in `prompts.TASK` and the `notes` field. To use your own domain, edit
`routes.yaml` + `eval_set.jsonl` (or pass `--routes` / `--dataset`). Check them with
`validate-dataset`.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # set GOOGLE_CLOUD_PROJECT
gcloud auth application-default login
gcloud services enable aiplatform.googleapis.com
```

| Variable | Default | Purpose |
|----------|---------|---------|
| `GOOGLE_CLOUD_PROJECT` | — | Google Cloud project for the enterprise endpoint (required for live runs) |
| `GOOGLE_CLOUD_LOCATION` | `global` | Endpoint location; Decision 2 must be available there |
| `GOOGLE_GENAI_USE_ENTERPRISE` | `true` | Enterprise endpoint (Vertex AI / Agent Platform) via ADC. `false` → Gemini Developer API with `GOOGLE_API_KEY` |
| `GOOGLE_GENAI_USE_VERTEXAI` | — | **Deprecated.** Honored only when `GOOGLE_GENAI_USE_ENTERPRISE` is unset (same precedence as the google-genai SDK) |
| `DECISION_LAB_GENERATIVE_MODEL` | `gemini-3.8-flash` | Router A model |
| `DECISION_LAB_ADK_MODEL` | = generative model | Router B model |
| `DECISION_LAB_THINKING_LEVEL` | `LOW` | Thinking level applied **identically** to A and B (`MINIMAL`/`LOW`/`MEDIUM`/`HIGH`; empty = model default). Not applicable to C (no generation). |
| `DECISION_LAB_DECISION_MODEL` | `gemini-decision-2` | Router C model |
| `DECISION_LAB_TIMEOUT_S` | `60` | Per-request timeout |
| `PRICE_*_PER_M` | see `.env.example` | USD/1M tokens used for cost estimates. **Check these against current list prices.** |

> Decision 2 / the Decisions API is in **Preview**. Make sure your project has access and that
> the model is available in your region.

## Running

Run these from `01-decision/`. The package adds the repo root to `sys.path` so `shared` can be
imported.

```bash
# Offline pipeline check: no API calls, fake keyword routers
python -m decision_lab run --dry-run

# Full three-way benchmark (3 passes for stable latency percentiles)
python -m decision_lab run --routers generative,adk,decision2 --repeats 3

# Focus on hard cases / quick iteration
python -m decision_lab run --category adversarial
python -m decision_lab run --routers decision2 --limit 10 -v

python -m decision_lab validate-dataset
python -m decision_lab list-routes
```

Main `run` flags: `--repeats`, `--concurrency` (keep at `1` for clean latency numbers),
`--warmup` (unrecorded calls per router, default 2), `--limit`, `--category`, `--out`.

## Outputs

Each run writes to `results/<UTC timestamp>_<live|dry-run>/`:

| File | Contents |
|------|----------|
| `summary.json` | Full report: environment, models, pricing, and per-router metrics, including the confusion matrix and accuracy by category |
| `summary.csv` | One row per router for spreadsheets / charts |
| `cases.csv` | One row per (router, case, repeat): prediction, correctness, confidence, latency, tokens, probabilities |
| `cases.jsonl` | The same data as JSON lines |

### Metrics

- **Accuracy / macro-F1**: an invalid or unparseable output counts as wrong.
- **Latency**: client-side wall clock (`perf_counter`), mean/p50/p95/p99. Failed requests are
  excluded.
- **Tokens**: input / output / thinking, from `usage_metadata` (A, B) or `usage` (C). For B these
  are summed over all model calls in the ADK run.
- **Confidence**: mean, mean when correct vs wrong, **ECE** (10 bins) and **Brier score** on the
  top-1 confidence. A and B *self-report* confidence; C returns calibrated probabilities. This
  is the most important qualitative difference.
- **Invalid outputs**: route not in the catalog or unparseable JSON.
- **Estimated cost**: input × input price + (output + thinking) × output price. Decision 2 is
  billed on input only.

## Testing

```bash
pytest                 # offline: mocked Gemini / Decisions / ADK clients, CLI, metrics
pytest -m live         # real API smoke test per router (needs credentials)
```

## Methodology notes and threats to validity

- **Same information for every router**: all three get the same route descriptions and the same
  task rules (`prompts.py`). Only the decision mechanism differs.
- **Same reasoning budget for A and B**: both use the same `ThinkingConfig` (`DECISION_LAB_THINKING_LEVEL`, default `LOW`), and it is recorded in `summary.json`. Thinking tokens are reported separately and counted in cost. Try `MINIMAL` vs `HIGH` to see the latency/accuracy trade-off.
- **Determinism**: A and B use `temperature=0`. Use `--repeats` to measure run-to-run variance.
- **Latency is measured from the client**, so it includes network time. Run from a VM in the same
  region for numbers close to production, and keep `--concurrency 1`.
- **Overhead of B**: ADK adds session management and event processing. This is intentional,
  because it shows what routing costs inside a real agent framework.
- **Dataset size**: 64 cases is enough to see differences, but not enough for fine-grained
  claims. Report confidence intervals, or extend the dataset before drawing strong conclusions.
- **Pricing changes over time**: cost figures are estimates based on the `PRICE_*` variables.

## How this feeds the rest of the lab

`shared/` (schemas, metrics, results writers, client factory) is written to be reused by
**02-cost** (token budgets), **04-observability** (latency/token telemetry) and
**05-human-approval**, which can use Decision 2's calibrated `confidence` as an escalation
threshold.
