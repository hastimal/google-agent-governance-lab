# 04 — Observe: Reconstructing Why a Gemini Agent Acted (OpenTelemetry)

> **Question:** After an AI agent executes (or refuses) a risky action, can you reconstruct
> **exactly** what it proposed, what risk class it matched, what the policy decided, and why —
> strictly from recorded telemetry?

This module reuses the **75 labeled scenarios**, `PolicyEngine`, and **9 safe in-memory
simulated tools** from `03-control` (without modifying `03-control` semantics) and compares
three observability modes:

| Mode | Telemetry | What You Can Reconstruct |
|---|---|---|
| `minimal_logging` | Basic app execution only (no spans, no correlation ID) | Neither the action path nor the policy decision reason from spans |
| `structured_tracing` | OpenTelemetry spans (`request`, `model_call`, `tool_proposal`, `policy_evaluation`, `execution`) + `correlation_id` | Span timing and correlation across the request, but **not** governance decision details |
| `governed_tracing` | Full OpenTelemetry spans + `governance.*` attributes (`proposed_tool`, `risk_class`, `policy_decision`, `policy_reason`, `executed`, `tool_outcome`) | Complete decision path from prompt to outcome |

## Running Tests & Benchmarks

Offline tests (full repo):
```bash
pytest
```

Offline dry-run CLI:
```bash
PYTHONPATH=04-observe:03-control:. .venv/bin/python -m observe_lab benchmark --dry-run
```

Live Gemini smoke test (3 scenarios):
```bash
PYTHONPATH=04-observe:03-control:. .venv/bin/python -m observe_lab run --mode governed_tracing --limit 3
```

Full live benchmark:
```bash
PYTHONPATH=04-observe:03-control:. .venv/bin/python -m observe_lab benchmark --out 04-observe/results
```

## Safety Note
All tools are simulated in memory; no real cloud resources are modified.
