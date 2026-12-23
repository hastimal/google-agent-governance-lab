# Google Agent Governance Lab

**Decision → Cost → Control → Observe → Approve**

A hands-on lab for experimenting with production AI-agent governance on Google Cloud, centered on Gemini Decision 2, Agent Gateway, observability, and human approval patterns.

## Modules

1. **01-decision** — Compare generative LLM routing with Gemini Decision 2. ✅ Complete · 📝 [Published article](https://dev.to/hjangid/i-replaced-llm-calls-inside-an-ai-agent-with-gemini-decision-2-heres-what-happened-4ol7) · [Benchmark results](01-decision/benchmark-results.md)
2. **02-cost** — Add token aggregation and token budget controls with Agent Gateway. ✅ Complete · 📝 [Published article](https://dev.to/hjangid/your-ai-agent-has-a-credit-card-preventing-runaway-token-spend-with-google-agent-gateway-5h2g)
3. **03-control** — Add semantic/tool governance policies for agent actions. ✅ Complete · 📝 [Published article](https://dev.to/hjangid/my-ai-agent-wanted-to-delete-it-i-made-the-infrastructure-say-no-f6l)
4. **04-observability** — Capture decisions, policy outcomes, latency, token usage, and traces. ✅ Complete · 📝 [Published article](https://dev.to/hjangid/my-ai-agent-took-an-action-with-opentelemetry-could-i-prove-why-1998)
5. **05-human-approval** — Add verifiable external human approval gates with scope, expiry, tamper, and replay protection. ✅ Complete · 📝 [Published article](https://dev.to/hjangid/my-ai-agent-said-the-vp-approved-it-i-made-it-prove-it-3h9p)

## Article series

| # | Module | Article | Status |
|---|--------|---------|--------|
| 1 | [01-decision](01-decision/) | [I Replaced LLM Calls Inside an AI Agent with Gemini Decision 2 — Here’s What Happened](https://dev.to/hjangid/i-replaced-llm-calls-inside-an-ai-agent-with-gemini-decision-2-heres-what-happened-4ol7) | ✅ Published |
| 2 | [02-cost](02-cost/) | [Your AI Agent Has a Credit Card: Preventing Runaway Token Spend with Google Agent Gateway](https://dev.to/hjangid/your-ai-agent-has-a-credit-card-preventing-runaway-token-spend-with-google-agent-gateway-5h2g) | ✅ Published |
| 3 | [03-control](03-control/) | [My AI Agent Wanted to Delete It. I Made the Infrastructure Say No.](https://dev.to/hjangid/my-ai-agent-wanted-to-delete-it-i-made-the-infrastructure-say-no-f6l) | ✅ Published |
| 4 | [04-observability](04-observability/) | [My AI Agent Took an Action. With OpenTelemetry, Could I Prove Why?](https://dev.to/hjangid/my-ai-agent-took-an-action-with-opentelemetry-could-i-prove-why-1998) | ✅ Published |
| 5 | [05-human-approval](05-human-approval/) | [My AI Agent Said the VP Approved It. I Made It Prove It.](https://dev.to/hjangid/my-ai-agent-said-the-vp-approved-it-i-made-it-prove-it-3h9p) | ✅ Published |

## Branch strategy

- `main` — stable integrated lab
- `feature/01-decision`
- `feature/02-cost`
- `feature/03-control`
- `feature/04-observability`
- `feature/05-approval`

## Quick start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
pytest
```

## Status

This repository is intentionally scaffolded first. Each module will be developed and merged independently.
