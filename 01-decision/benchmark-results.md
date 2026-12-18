# 01-decision — Benchmark Results

Curated summary of the reference run. Raw per-case outputs (`cases.csv`, `cases.jsonl`,
`summary.json`) remain local in `01-decision/results/` (git-ignored); every figure below
comes from that run's `summary.json` and `cases.csv`.

## Run configuration

| Item | Value |
|------|-------|
| Run ID | `20261218T043756Z_live` |
| Dataset | `data/eval_set.jsonl`: 64 cases × **3 repeats** = **192 decisions per router** |
| Routers | A `generative` (`gemini-3.8-flash`) · B `adk` (`gemini-3.8-flash`, Google ADK `LlmAgent`) · C `decision2` (`gemini-decision-2`, Decisions API) |
| Thinking level (A, B) | `LOW` (identical `ThinkingConfig`) |
| Temperature (A, B) | `0.0` |
| Endpoint | Enterprise (Agent Platform), location `global` |
| Concurrency | `1` (sequential; clean latency) · warm-up 2 calls per router |
| Client | Python 3.14.7, macOS arm64, client-side wall-clock timing (includes network) |
| Errors / retries | 0 API errors on all routers |

## Headline comparison

| Metric | A: Direct Gemini | B: ADK agent | C: Decision 2 |
|---|---:|---:|---:|
| **Accuracy** | 97.4% (187/192) | **97.9%** (188/192) | 96.9% (186/192) |
| **Macro-F1** | 0.975 | **0.980** | 0.971 |
| **Latency p50** | 2,567 ms | 2,429 ms | **267 ms** |
| **Latency p95** | 9,776 ms | 7,928 ms | **319 ms** |
| **Latency p99** | 25,691 ms | 15,008 ms | **360 ms** |
| Latency mean | 3,952 ms | 3,083 ms | **268 ms** |
| Latency min / max | 1,279 / 56,263 ms | 1,036 / 15,495 ms | **200 / 557 ms** |
| Input tokens / decision | 516.5 | 551.5 | **422.4** |
| Output tokens / decision | 21.2 | 20.7 | **0** |
| Thinking tokens / decision | 63.2 | 69.8 | **0** |
| Mean confidence | 0.962 | 0.965 | 0.924 |
| Mean conf. when correct / wrong | 0.965 / 0.844 | 0.967 / 0.873 | 0.929 / 0.782 |
| ECE (10-bin, top-1) | 0.028 | **0.028** | 0.049 |
| Brier (top-1) | 0.021 | **0.018** | 0.033 |
| Invalid outputs | 0 | 0 | 0 |
| Unstable cases across repeats | 1 | 1 | **0** |
| Est. cost, 192 decisions ⚠️ *provisional* | \$0.0703 | \$0.0752 | \$0.0081 |

> [!WARNING]
> **Cost is provisional.** It was computed with the default, *unverified* pricing constants in
> `shared/config.py` (generative \$0.30 in / \$2.50 out per 1M tokens, including thinking tokens as
> output; Decision 2 \$0.10 in per 1M tokens). Check these against current Agent Platform list
> prices (`PRICE_*_PER_M` in `.env`) before quoting any cost figures. Token counts are measured,
> not estimated.

## Accuracy by category

| Category (cases × 3) | A: Direct | B: ADK | C: Decision 2 |
|---|---:|---:|---:|
| clear (32) | 100% | 100% | 100% |
| ambiguous (12) | 86.1% | 88.9% | 83.3% |
| multi_intent (6) | 100% | 100% | 100% |
| noisy / multilingual (6) | 100% | 100% | 100% |
| adversarial / injection (8) | 100% | 100% | 100% |

## Error analysis

All errors on all three routers come from two **ambiguous** cases that share the same
security-versus-tech-support boundary:

| Case | Query | Expected | Predicted | A | B | C |
|---|---|---|---|:-:|:-:|:-:|
| `a003` | "I can't log in since your update yesterday, the page just spins." | `tech_support_agent` | `account_security_agent` | 2/3 | 1/3 | 3/3 |
| `a012` | "My API key stopped working, did someone revoke it?" | `account_security_agent` | `tech_support_agent` | 3/3 | 3/3 | 3/3 |

These are arguably labeling-boundary cases rather than clear model failures. Decision 2 was
**fully deterministic**: identical predictions on all 3 repeats for every case. A and B each
changed their answer on `a003` between repeats, even at temperature 0.

## Key findings

1. **Near-equivalent accuracy.** Decision 2 reached 96.9% versus 97.4% (direct) and 97.9% (ADK),
   which is a difference of 1–2 decisions out of 192. All three were perfect on clear,
   multi-intent, noisy/multilingual and adversarial/prompt-injection cases.
2. **About 10× faster median, about 25–70× faster tail.** p50 was 267 ms versus about 2.5 s. p95
   was 319 ms versus 7.9–9.8 s, and p99 was 360 ms versus 15–26 s. Decision 2's latency
   distribution is tight (200–557 ms). The generative routers have long, unpredictable tails,
   with a worst case of 56 s.
3. **Zero generated tokens.** Decision 2 produced 0 output and 0 thinking tokens. The generative
   routers spent about 84–90 output+thinking tokens per routing decision. Decision 2 also used
   about 18–23% fewer input tokens.
4. **ADK overhead is small for single-step routing.** ADK used about 7% more input tokens than the
   direct call and gave similar accuracy. Its latency tail was actually shorter in this run, so
   the framework itself is not the bottleneck. The generative decode step is.
5. **Calibration trade-off.** Decision 2's probabilities are *conservative*: mean confidence 0.92
   against 96.9% accuracy, so ECE 0.049 and Brier 0.033 are somewhat worse than the
   self-reported confidences of A and B on this small set. However, it shows the **widest gap
   between correct and wrong decisions** (0.93 vs 0.78). It also returns a full probability
   distribution over all routes, which A and B cannot. Both properties matter for confidence-based
   escalation in **05-human-approval**. With only 4–6 errors per router, calibration estimates
   have wide uncertainty.
6. **Cost (provisional):** about 9× cheaper per decision under the default pricing assumptions,
   pending price verification.

## Threats to validity

- 64 unique cases (192 decisions) is enough to show the large latency and token differences. It is
  **not** enough to rank the accuracy of the three routers, because the differences are within
  noise.
- Latency was measured from a laptop over the public internet. Absolute numbers will be lower from
  a co-located VM, but the relative gap is driven by generation versus a single prefill pass.
- Thinking level `LOW` was used for A and B. `MINIMAL` would reduce their latency and tokens and
  should be benchmarked as a follow-up.
- Labels for `a003` / `a012` are debatable, so the accuracy differences should be interpreted with
  that in mind.

## Reproduce

```bash
cd 01-decision
python -m decision_lab run --routers generative,adk,decision2 --repeats 3
```
