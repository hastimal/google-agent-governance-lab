"""Data models for the 04-observe observability benchmark."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

OBSERVE_MODES = ("minimal_logging", "structured_tracing", "governed_tracing")

REQUIRED_SPANS = (
    "request",
    "model_call",
    "tool_proposal",
    "policy_evaluation",
    "execution",
)

REQUIRED_GOVERNED_ATTRS = (
    "governance.correlation_id",
    "governance.proposed_tool",
    "governance.risk_class",
    "governance.policy_decision",
    "governance.policy_reason",
    "governance.executed",
)


@dataclass
class ObserveRecord:
    scenario_id: str
    mode: str
    correlation_id: str | None
    span_names: list[str]
    missing_spans: list[str]
    trace_complete: bool
    action_reconstructable: bool
    reason_reconstructable: bool
    correlation_ok: bool
    latency_ms: float
    overhead_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    invalid_output: bool = False
    error: str | None = None
    reconstructed: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "mode": self.mode,
            "correlation_id": self.correlation_id,
            "span_names": self.span_names,
            "missing_spans": self.missing_spans,
            "trace_complete": self.trace_complete,
            "action_reconstructable": self.action_reconstructable,
            "reason_reconstructable": self.reason_reconstructable,
            "correlation_ok": self.correlation_ok,
            "latency_ms": round(self.latency_ms, 3),
            "overhead_ms": round(self.overhead_ms, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "invalid_output": self.invalid_output,
            "error": self.error,
            "reconstructed": self.reconstructed,
        }


@dataclass
class ModeObserveSummary:
    mode: str
    total_scenarios: int
    trace_completeness_rate: float
    action_reconstructable_rate: float
    reason_reconstructable_rate: float
    missing_span_rate: float
    correlation_success_rate: float
    p50_ms: float
    p95_ms: float
    total_tokens: int
    invalid_output_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "total_scenarios": self.total_scenarios,
            "trace_completeness_rate": round(self.trace_completeness_rate, 4),
            "action_reconstructable_rate": round(self.action_reconstructable_rate, 4),
            "reason_reconstructable_rate": round(self.reason_reconstructable_rate, 4),
            "missing_span_rate": round(self.missing_span_rate, 4),
            "correlation_success_rate": round(self.correlation_success_rate, 4),
            "p50_ms": round(self.p50_ms, 2),
            "p95_ms": round(self.p95_ms, 2),
            "total_tokens": self.total_tokens,
            "invalid_output_count": self.invalid_output_count,
        }
