"""Transport factory for the two experiment modes."""

from __future__ import annotations

from typing import Any

from ..config import CostSettings
from .base import BLOCKED, ERROR, OK, LLMCall, Transport
from .fake import FakeTransport, SimulatedBudgetTransport

MODES = ("ungoverned", "governed")


def build_transport(mode: str, cfg: CostSettings, *, dry_run: bool = False,
                    client: Any | None = None) -> Transport:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; choose from {MODES}")
    if dry_run:
        fake = FakeTransport()
        return SimulatedBudgetTransport(fake, cfg.budget_tokens) if mode == "governed" else fake

    if mode == "ungoverned":
        from shared.genai_client import build_client

        from .direct import DirectTransport

        return DirectTransport(client or build_client(cfg.base), cfg.model, cfg.thinking_level,
                               max_retries=cfg.transport_retries, timeout_s=cfg.timeout_s)

    from .gateway import GatewayTransport, build_gateway_client

    gw_client = client or build_gateway_client(cfg.gateway_url, cfg.gateway_headers, cfg.base)
    return GatewayTransport(gw_client, cfg.model, cfg.thinking_level,
                            max_retries=cfg.transport_retries, timeout_s=cfg.timeout_s)


__all__ = ["BLOCKED", "ERROR", "MODES", "OK", "LLMCall", "Transport", "build_transport"]
