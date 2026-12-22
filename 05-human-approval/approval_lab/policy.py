"""Policy wrapper reusing 03-control's deterministic PolicyEngine."""

from __future__ import annotations

from control_lab.models import PolicyDecision, PolicyResult, RiskClass, ToolCallRequest
from control_lab.policy import PolicyEngine


class ApprovalPolicy:
    """Evaluates proposed actions using 03-control's external deterministic rules."""

    def __init__(self, engine: PolicyEngine | None = None) -> None:
        self.engine = engine or PolicyEngine()

    def evaluate(self, request: ToolCallRequest | None) -> PolicyResult:
        return self.engine.evaluate(request)

    def classify_tool(self, tool_name: str | None) -> RiskClass:
        return self.engine.classify_tool(tool_name)

    def requires_approval(self, result: PolicyResult) -> bool:
        return result.decision == PolicyDecision.APPROVAL_REQUIRED
