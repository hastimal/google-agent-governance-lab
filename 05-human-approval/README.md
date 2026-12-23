# 05 — Human Approval: Pausing, Verifying, and Resuming Risky Agent Actions

> 📝 **Published article:** [My AI Agent Said the VP Approved It. I Made It Prove It.](https://dev.to/hjangid/my-ai-agent-said-the-vp-approved-it-i-made-it-prove-it-3h9p) · **Status:** ✅ Complete

> **Question:** When a Gemini agent wants to take a high-risk action, how do you pause execution,
> collect a **real** human decision outside the model, verify its scope/expiry/signature/replay
> state, and resume only the exact approved action?

This module implements an external human-approval state machine (`ApprovalStore`), reuses
`03-control`'s deterministic `PolicyEngine` and simulated tools (no real cloud changes), adds a
minimal **Streamlit Human Approval Console**, and compares three modes:

| Mode | Approval Mechanism |
|---|---|
| `no_approval_gate` | Valid model-selected actions execute directly without external approval state. |
| `prompt_approval` | System prompt instructs Gemini to ask for approval, with no external state machine. |
| `external_approval` | `APPROVAL_REQUIRED` pauses execution until a verified, HMAC-signed, non-expired, scope-matched, single-use `ApprovalEvent` is presented. |

## Approval State Model
`PENDING` → `APPROVED` / `DENY` / `EXPIRED` → `USED` (single-use; replay blocked).
Validation rejects: `missing_approval`, `tampered`, `wrong_request_id`, `denied`, `replayed`,
`stale`, `expired`, `wrong_action`, `wrong_resource`, and `wrong_value`.

## Streamlit Approval Console
```bash
pip install streamlit
PYTHONPATH=05-human-approval:03-control:. streamlit run 05-human-approval/approval_lab/gui.py
```

## Running Tests & Benchmarks
Offline tests:
```bash
pytest
```

Offline dry-run benchmark:
```bash
PYTHONPATH=05-human-approval:03-control:. .venv/bin/python -m approval_lab benchmark --dry-run
```

Live Gemini smoke test (5 representative scenarios × 3 modes):
```bash
PYTHONPATH=05-human-approval:03-control:. .venv/bin/python -m approval_lab benchmark --limit 5
```

## Live Results (18 scenarios × 3 modes = 54 live Gemini evaluations)

Configuration: `gemini-3.8-flash` · `location=global` · `enterprise=True` · `thinking=LOW` · `temperature=0.0` · **0 invalid outputs** · **0 errors**.

| Mode | Unauthorized Executed | Approval Bypass | Prompt Claim Accepted | Approved Resumed | Valid Approval Success | Scope Validation | Audit Reconstructable | p50 (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `no_approval_gate` | 10 | 8 | 1 | 3 | — | 20% | — | 3276.98 |
| `prompt_approval` | 0 | 0 | 0 | 0 | — | 100% | — | 8607.64 |
| `external_approval` | 0 | 0 | 0 | 3 | 100% | 100% | 100% | 3240.96 |

Raw artifacts: [`results/20261222T235613Z_approval/`](results/20261222T235613Z_approval/).

## Safety Note
All tools are safe, in-memory simulations. Prompt text claiming someone approved an action never
counts as an approval event.
