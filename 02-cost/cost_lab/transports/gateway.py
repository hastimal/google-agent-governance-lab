"""Mode B — governed: the same Gemini request, routed through Google Agent Gateway.

The gateway (self-managed, with a TokenAggregationPolicy + TokenBudgetPolicy)
counts tokens per pool and returns HTTP 429 once the pool is exhausted. This
transport does NOT enforce anything itself; it only routes traffic to the
gateway and classifies the gateway's 429 as a budget block (no retry).
"""

from __future__ import annotations

from typing import Any

from .base import BLOCKED, LLMCall
from .direct import DirectTransport

BUDGET_HINTS = ("budget", "token pool", "tokenbudget", "token limit", "quota exceeded")


def is_budget_block(exc: Exception, status: int | None, treat_all_429: bool = True) -> bool:
    """Gateway budget 429 vs. other errors.

    On the gateway path a 429 is treated as a budget block by default (backend
    rate-limit 429s are rare at lab volume and retrying a budget block would be
    wrong). Set ``treat_all_429=False`` to require a budget hint in the message.
    """
    if status != 429:
        return False
    if treat_all_429:
        return True
    msg = str(exc).lower()
    return any(h in msg for h in BUDGET_HINTS)


def build_gateway_client(gateway_url: str, headers: dict[str, str], settings: Any) -> Any:
    """google-genai client whose requests go to the Agent Gateway endpoint."""
    if not gateway_url:
        raise ValueError(
            "COST_LAB_GATEWAY_URL is not set; governed live mode needs a self-managed "
            "Agent Gateway endpoint (see 02-cost/policies/README.md)"
        )
    from google import genai
    from google.genai import types

    return genai.Client(
        enterprise=True,
        project=settings.project_id,
        location=settings.location,
        http_options=types.HttpOptions(base_url=gateway_url, headers=headers or None),
    )


class GatewayTransport(DirectTransport):
    name = "agent_gateway"
    governed = True

    def __init__(self, *args: Any, treat_all_429: bool = True, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.treat_all_429 = treat_all_429

    def classify_error(self, exc: Exception, status: int | None) -> LLMCall | None:
        if is_budget_block(exc, status, self.treat_all_429):
            return LLMCall(status=BLOCKED, http_status=status, enforced_by="agent_gateway",
                           error=f"{type(exc).__name__}: {exc}")
        return None
