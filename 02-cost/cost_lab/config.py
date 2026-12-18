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

    # Agent Gateway (mode B). The governed client sends Gemini traffic to this base URL.
    gateway_url: str = field(default_factory=lambda: os.getenv("COST_LAB_GATEWAY_URL", "").strip())
    gateway_headers: dict[str, str] = field(default_factory=_headers)
    # Budget configured in the gateway TokenBudgetPolicy (reporting + dry-run simulator only;
    # in live governed mode the GATEWAY enforces, never this client).
    budget_tokens: int = field(default_factory=lambda: _int("COST_LAB_BUDGET_TOKENS", 5000))
    alert_pct: float = field(default_factory=lambda: _float("COST_LAB_ALERT_PCT", 0.8))

    # Client-side lab safety caps — keep ungoverned runs from really running away.
    max_steps: int = field(default_factory=lambda: _int("COST_LAB_MAX_STEPS", 25))
    max_tokens_safety: int = field(default_factory=lambda: _int("COST_LAB_MAX_TOKENS_SAFETY", 60000))
    transport_retries: int = field(default_factory=lambda: _int("COST_LAB_TRANSPORT_RETRIES", 2))
    timeout_s: float = field(default_factory=lambda: _float("COST_LAB_TIMEOUT_S", 60.0))
