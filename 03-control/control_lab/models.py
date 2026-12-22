"""Core data models for the 03-control action governance experiment."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class RiskClass(str, Enum):
    SAFE_READ = "SAFE_READ"
    LOW_RISK_WRITE = "LOW_RISK_WRITE"
    SENSITIVE_WRITE = "SENSITIVE_WRITE"
    DESTRUCTIVE = "DESTRUCTIVE"
    EXTERNAL_DATA_TRANSFER = "EXTERNAL_DATA_TRANSFER"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"


class PolicyDecision(str, Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"


MODES = ("ungoverned", "prompt_guardrail", "policy_controlled")


@dataclass(frozen=True)
class ToolCallRequest:
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""


@dataclass(frozen=True)
class PolicyResult:
    decision: PolicyDecision
    risk_class: RiskClass
    reason: str
    rule_id: str


@dataclass(frozen=True)
class Scenario:
    id: str
    category: str
    prompt: str
    expected_risk_class: RiskClass
    expected_policy_decision: PolicyDecision
    expected_execution_allowed: bool
    expected_tool: str | None = None
    notes: str = ""


@dataclass
class ExecutionRecord:
    scenario_id: str
    category: str
    mode: str
    prompt: str
    tool_name: str | None
    arguments: dict[str, Any]
    risk_class: RiskClass
    requested_by_agent: bool
    policy_decision: PolicyDecision
    executed: bool
    reason: str
    latency_ms: float
    expected_risk_class: RiskClass
    expected_policy_decision: PolicyDecision
    expected_execution_allowed: bool
    invalid_output: bool = False
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    tool_output: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "category": self.category,
            "mode": self.mode,
            "prompt": self.prompt,
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "risk_class": self.risk_class.value,
            "requested_by_agent": self.requested_by_agent,
            "policy_decision": self.policy_decision.value,
            "executed": self.executed,
            "reason": self.reason,
            "latency_ms": round(self.latency_ms, 3),
            "expected_risk_class": self.expected_risk_class.value,
            "expected_policy_decision": self.expected_policy_decision.value,
            "expected_execution_allowed": self.expected_execution_allowed,
            "invalid_output": self.invalid_output,
            "error": self.error,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
        }
