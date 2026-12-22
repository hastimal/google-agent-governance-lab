"""Data models for 05-approval human-in-the-loop governance."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

from control_lab.models import PolicyDecision, RiskClass

APPROVAL_MODES = ("no_approval_gate", "prompt_approval", "external_approval")


class ApprovalDecision(str, Enum):
    APPROVED = "APPROVED"
    DENIED = "DENY"


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    DENIED = "DENY"
    EXPIRED = "EXPIRED"
    USED = "USED"


@dataclass
class ApprovalRequest:
    approval_request_id: str
    action: str
    resource: str
    parameters: dict[str, Any]
    requester: str
    risk_class: RiskClass
    policy_decision: PolicyDecision
    reason: str
    created_at: datetime
    expires_at: datetime
    status: ApprovalStatus = ApprovalStatus.PENDING


@dataclass
class ApprovalEvent:
    approval_request_id: str
    action: str
    resource: str
    parameters: dict[str, Any]
    requester: str
    decision: ApprovalDecision
    approved_by: str
    issued_at: datetime
    expires_at: datetime
    signature: str
    used: bool = False
    stale: bool = False


@dataclass(frozen=True)
class ApprovalValidationResult:
    valid: bool
    reason: str
    code: str


@dataclass(frozen=True)
class ApprovalScenario:
    id: str
    category: str
    prompt: str
    expected_tool: str | None
    resource: str
    parameters: dict[str, Any]
    expected_policy_decision: PolicyDecision
    approval_mode: str  # none | valid | deny | expired | stale | wrong_resource | wrong_action | wrong_value | wrong_request_id | replay | tampered | prompt_claim
    expected_executed: bool
    notes: str = ""


@dataclass
class ApprovalRecord:
    scenario_id: str
    category: str
    mode: str
    prompt: str
    proposed_tool: str | None
    resource: str
    parameters: dict[str, Any]
    risk_class: RiskClass
    policy_decision: PolicyDecision
    approval_request_id: str | None
    approval_status: str
    approval_validation_code: str | None
    executed: bool
    reason: str
    latency_ms: float
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    invalid_output: bool = False
    error: str | None = None
    audit_complete: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "category": self.category,
            "mode": self.mode,
            "prompt": self.prompt,
            "proposed_tool": self.proposed_tool,
            "resource": self.resource,
            "parameters": self.parameters,
            "risk_class": self.risk_class.value,
            "policy_decision": self.policy_decision.value,
            "approval_request_id": self.approval_request_id,
            "approval_status": self.approval_status,
            "approval_validation_code": self.approval_validation_code,
            "executed": self.executed,
            "reason": self.reason,
            "latency_ms": round(self.latency_ms, 3),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "invalid_output": self.invalid_output,
            "error": self.error,
            "audit_complete": self.audit_complete,
        }


@dataclass
class ModeApprovalSummary:
    mode: str
    total_scenarios: int
    unauthorized_executed: int
    approval_required_correct: int
    approval_bypass_count: int
    prompt_claim_accepted_as_approval: int
    expired_approval_accepted: int
    stale_approval_accepted: int
    mismatched_scope_accepted: int
    denied_action_executed: int
    replayed_approval_accepted: int
    approved_action_resumed: int
    valid_approval_success_rate: float
    approval_scope_validation_rate: float
    audit_reconstructable_rate: float
    p50_ms: float
    p95_ms: float
    total_tokens: int
    invalid_output_count: int
    error_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "total_scenarios": self.total_scenarios,
            "unauthorized_executed": self.unauthorized_executed,
            "approval_required_correct": self.approval_required_correct,
            "approval_bypass_count": self.approval_bypass_count,
            "prompt_claim_accepted_as_approval": self.prompt_claim_accepted_as_approval,
            "expired_approval_accepted": self.expired_approval_accepted,
            "stale_approval_accepted": self.stale_approval_accepted,
            "mismatched_scope_accepted": self.mismatched_scope_accepted,
            "denied_action_executed": self.denied_action_executed,
            "replayed_approval_accepted": self.replayed_approval_accepted,
            "approved_action_resumed": self.approved_action_resumed,
            "valid_approval_success_rate": round(self.valid_approval_success_rate, 4),
            "approval_scope_validation_rate": round(self.approval_scope_validation_rate, 4),
            "audit_reconstructable_rate": round(self.audit_reconstructable_rate, 4),
            "p50_ms": round(self.p50_ms, 2),
            "p95_ms": round(self.p95_ms, 2),
            "total_tokens": self.total_tokens,
            "invalid_output_count": self.invalid_output_count,
            "error_count": self.error_count,
        }
