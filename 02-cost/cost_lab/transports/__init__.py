"""Transport factory for the two experiment modes."""

from __future__ import annotations

from typing import Any

from ..config import CostSettings
from .base import BLOCKED, ERROR, OK, LLMCall, Transport
from .fake import FakeTransport, SimulatedBudgetTransport

MODES = ("ungoverned", "governed")


def gateway_headers(cfg: CostSettings, token_group: str | None) -> dict[str, str]:
    """Static gateway headers + the per-scenario token-group header."""
    headers = dict(cfg.gateway_headers)
    if token_group:
        headers[cfg.token_group_header] = token_group
    return headers


def build_transport(mode: str, cfg: CostSettings, *, dry_run: bool = False,
                    client: Any | None = None, token_group: str | None = None,
                    budget_tokens: int | None = None) -> Transport:
    """``token_group`` selects the gateway pool (native); ``budget_tokens`` sizes the dry-run
    simulator and the lab budget controller (defaults to ``cfg.budget_override`` or 5000).

    Governed live mode by ``cfg.enforcement_mode``:
      native -> GatewayTransport (Agent Gateway TokenBudgetPolicy enforces; 429 = agent_gateway)
      lab    -> LabBudgetController(GatewayTransport) (enforced_by = lab_budget_controller)
    Never falls back from native to lab."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; choose from {MODES}")
    if dry_run:
        fake = FakeTransport()
        if mode == "ungoverned":
            return fake
        budget = cfg.budget_override or budget_tokens or 5000
        return SimulatedBudgetTransport(fake, budget)

    if mode == "ungoverned":
        from shared.genai_client import build_client

        from .direct import DirectTransport

        return DirectTransport(client or build_client(cfg.base), cfg.model, cfg.thinking_level,
                               max_retries=cfg.transport_retries, timeout_s=cfg.timeout_s)

    from .gateway import GatewayTransport, build_gateway_client

    headers = gateway_headers(cfg, token_group)
    gw_client = client or build_gateway_client(cfg.gateway_mode, cfg.gateway_url,
                                               cfg.gateway_region, headers, cfg.base)
    t = GatewayTransport(gw_client, cfg.model, cfg.thinking_level,
                         max_retries=cfg.transport_retries, timeout_s=cfg.timeout_s,
                         # lab mode: no native token policy exists, so a gateway 429 is NOT
                         # a budget block (it is retried / reported as an error instead)
                         budget_429=cfg.enforcement_mode == "native")
    t.token_group = token_group
    t.gateway_mode = cfg.gateway_mode
    if cfg.enforcement_mode == "lab":
        from .lab_budget import LabBudgetController

        budget = cfg.budget_override or budget_tokens or 5000
        return LabBudgetController(t, budget)
    return t


__all__ = ["BLOCKED", "ERROR", "MODES", "OK", "LLMCall", "Transport", "build_transport",
           "gateway_headers"]
