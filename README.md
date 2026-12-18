# Google Agent Governance Lab

**Decision → Cost → Control → Observe → Approve**

A hands-on lab for experimenting with production AI-agent governance on Google Cloud, centered on Gemini Decision 2, Agent Gateway, observability, and human approval patterns.

## Modules

1. **01-decision** — Compare generative LLM routing with Gemini Decision 2.
2. **02-cost** — Add token aggregation and token budget controls with Agent Gateway.
3. **03-control** — Add semantic/tool governance policies for agent actions.
4. **04-observability** — Capture decisions, policy outcomes, latency, token usage, and traces.
5. **05-human-approval** — Add confidence-aware escalation and human approval gates.

## Planned article series

1. **I Replaced LLM Calls Inside an AI Agent with Gemini Decision 2 — Here’s What Happened**
2. **Your AI Agent Has a Credit Card: Preventing Runaway Token Spend with Google Agent Gateway**
3. **Can an AI Agent Know When NOT to Act? Building Governed AI Agents with Google Agent Gateway**
4. **Can You Observe Why an AI Agent Made a Decision?**
5. **When Should an AI Agent Ask a Human? Building Confidence-Aware Approval Gates**

## Branch strategy

- `main` — stable integrated lab
- `feature/01-decision`
- `feature/02-cost`
- `feature/03-control`
- `feature/04-observability`
- `feature/05-human-approval`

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
