"""Module-02 configuration (environment-driven, layered on ``shared.config``)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from shared.config import Settings, get_settings


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _headers() -> dict[str, str]:
    raw = os.getenv("COST_LAB_GATEWAY_HEADERS", "").strip()
    if not raw:
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("COST_LAB_GATEWAY_HEADERS must be a JSON object")
    return {str(k): str(v) for k, v in value.items()}


@dataclass(frozen=True)
class CostSettings:
    base: Settings = field(default_factory=get_settings)
    model: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_MODEL", get_settings().generative_model))
    thinking_level: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_THINKING_LEVEL", get_settings().thinking_level).strip().upper())

    # Agent Gateway (mode B).
    #   regional_endpoint (default): standard regional model endpoint in the gateway's region;
    #     enforcement comes from the Agent Gateway binding on the network path.
    #   proxy_url: send requests to COST_LAB_GATEWAY_URL (only if your deployment exposes one).
    gateway_mode: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_GATEWAY_MODE", "regional_endpoint").strip().lower())
    gateway_region: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_GATEWAY_REGION", "").strip())
    gateway_url: str = field(default_factory=lambda: os.getenv("COST_LAB_GATEWAY_URL", "").strip())
    gateway_headers: dict[str, str] = field(default_factory=_headers)
    # Request header the TokenAggregationPolicy matches to assign a token group.
    # The governed client sets it to the scenario's `token_group` (one pool per scenario).
    token_group_header: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_TOKEN_GROUP_HEADER", "x-cost-lab-token-group").strip())
    # Optional global override of every scenario's budget (dry-run simulator + reporting).
    # Unset -> use each scenario's `budget_tokens`, which must equal its gateway pool maxTokens.
    # In live governed mode the GATEWAY enforces, never this client.
    budget_override: int | None = field(default_factory=lambda: (
        _int("COST_LAB_BUDGET_TOKENS", 0) or None))
    alert_pct: float = field(default_factory=lambda: _float("COST_LAB_ALERT_PCT", 0.8))

    # Client-side lab safety caps — keep ungoverned runs from really running away.
    max_steps: int = field(default_factory=lambda: _int("COST_LAB_MAX_STEPS", 25))
    max_tokens_safety: int = field(default_factory=lambda: _int("COST_LAB_MAX_TOKENS_SAFETY", 60000))
    transport_retries: int = field(default_factory=lambda: _int("COST_LAB_TRANSPORT_RETRIES", 2))
    timeout_s: float = field(default_factory=lambda: _float("COST_LAB_TIMEOUT_S", 60.0))

    # Who enforces the governed budget:
    #   native: Google Agent Gateway TokenBudgetPolicy (authoritative; HTTP 429 from the gateway)
    #   lab:    in-workload LabBudgetController (Preview API unavailable); never "agent_gateway"
    enforcement_mode: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_ENFORCEMENT_MODE", "native").strip().lower())
    # Reporting only: result of check_token_policy_access.sh ("true" | "false" | "unknown")
    native_token_policy_available: str = field(default_factory=lambda: os.getenv(
        "COST_LAB_NATIVE_TOKEN_POLICY_AVAILABLE", "unknown").strip().lower())

    def __post_init__(self) -> None:
        if self.enforcement_mode not in ENFORCEMENT_MODES:
            raise ValueError(f"COST_LAB_ENFORCEMENT_MODE={self.enforcement_mode!r} is invalid; "
                             f"use one of {ENFORCEMENT_MODES}")
        if self.native_token_policy_available not in ("true", "false", "unknown"):
            raise ValueError("COST_LAB_NATIVE_TOKEN_POLICY_AVAILABLE must be true|false|unknown")

    @property
    def governed_enforcer(self) -> str:
        return "agent_gateway" if self.enforcement_mode == "native" else "lab_budget_controller"


ENFORCEMENT_MODES = ("native", "lab")
