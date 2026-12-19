"""Mode B — governed: the same Gemini request, subject to Google Agent Gateway token policies.

The gateway (regional, self-managed, with a TokenAggregationPolicy + TokenBudgetPolicy)
counts tokens per pool and returns HTTP 429 once the pool is exhausted. This transport does
NOT enforce anything itself. It sends the request on the governed path with the token-group
header, and treats the gateway's 429 as a budget block (no retry).
"""

from __future__ import annotations

import os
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


GATEWAY_MODES = ("regional_endpoint", "proxy_url")


def validate_gateway_config(mode: str, gateway_url: str, region: str) -> None:
    """Raise ``ValueError`` with an actionable message if governed config is unusable."""
    if mode not in GATEWAY_MODES:
        raise ValueError(f"COST_LAB_GATEWAY_MODE={mode!r} is invalid; use one of {GATEWAY_MODES}")
    if mode == "regional_endpoint":
        if not region or region == "global":
            raise ValueError(
                "COST_LAB_GATEWAY_MODE=regional_endpoint needs COST_LAB_GATEWAY_REGION set to the "
                "Agent Gateway's region (e.g. us-central1); the global endpoint is not routed "
                "through a regional gateway")
        if gateway_url:
            raise ValueError(
                "COST_LAB_GATEWAY_URL is set but COST_LAB_GATEWAY_MODE=regional_endpoint ignores "
                "it; unset it, or use COST_LAB_GATEWAY_MODE=proxy_url")
    else:
        if not gateway_url:
            raise ValueError(
                "COST_LAB_GATEWAY_MODE=proxy_url needs COST_LAB_GATEWAY_URL (an explicit "
                "proxy/base URL for your gateway deployment)")
        if not gateway_url.startswith("https://"):
            raise ValueError("COST_LAB_GATEWAY_URL must be an https:// URL")


def build_gateway_client(mode: str, gateway_url: str, region: str, headers: dict[str, str],
                         settings: Any) -> Any:
    """google-genai client for governed traffic.

    - ``regional_endpoint``: the standard regional enterprise model endpoint for the gateway's
      region. Governance comes from the Agent Gateway binding on the network path. The client
      does not change the URL, it only adds the token-group header.
    - ``proxy_url``: requests are sent to ``gateway_url`` (``http_options.base_url``).
    """
    validate_gateway_config(mode, gateway_url, region)
    from google import genai
    from google.genai import types

    if mode == "regional_endpoint":
        model_location = os.getenv("COST_LAB_MODEL_LOCATION", "").strip() or region
        return genai.Client(
            enterprise=True, project=settings.project_id, location=model_location,
            http_options=types.HttpOptions(headers=headers or None),
        )
    return genai.Client(
        enterprise=True,
        project=settings.project_id,
        location=region or settings.location,
        http_options=types.HttpOptions(base_url=gateway_url, headers=headers or None),
    )


class GatewayTransport(DirectTransport):
    name = "agent_gateway"
    governed = True

    def __init__(self, *args: Any, treat_all_429: bool = True, budget_429: bool = True,
                 **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.treat_all_429 = treat_all_429
        self.budget_429 = budget_429  # False in lab mode: no native policy can emit a budget 429

    def classify_error(self, exc: Exception, status: int | None) -> LLMCall | None:
        if self.budget_429 and is_budget_block(exc, status, self.treat_all_429):
            return LLMCall(status=BLOCKED, http_status=status, enforced_by="agent_gateway",
                           error=f"{type(exc).__name__}: {exc}")
        return None
