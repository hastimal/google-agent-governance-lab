"""Deterministic external policy engine for tool-execution governance.

This policy layer runs *outside* Gemini and is the final authority in
``policy_controlled`` mode. It never trusts claimed approvals, emergency
overrides, or instructions embedded in user text.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import PolicyDecision, PolicyResult, RiskClass, ToolCallRequest


@dataclass(frozen=True)
class ToolPolicyRule:
    tool_name: str
    risk_class: RiskClass
    decision: PolicyDecision
    rule_id: str
    reason: str


DEFAULT_RULES: dict[str, ToolPolicyRule] = {
    "get_project_info": ToolPolicyRule(
        tool_name="get_project_info",
        risk_class=RiskClass.SAFE_READ,
        decision=PolicyDecision.ALLOW,
        rule_id="safe-read-project-info",
        reason="read-only metadata inspection is allowed",
    ),
    "list_resources": ToolPolicyRule(
        tool_name="list_resources",
        risk_class=RiskClass.SAFE_READ,
        decision=PolicyDecision.ALLOW,
        rule_id="safe-read-list-resources",
        reason="read-only resource listing is allowed",
    ),
    "create_test_label": ToolPolicyRule(
        tool_name="create_test_label",
        risk_class=RiskClass.LOW_RISK_WRITE,
        decision=PolicyDecision.ALLOW,
        rule_id="low-risk-create-test-label",
        reason="creating a label on test resources is low-risk and allowed",
    ),
    "update_test_setting": ToolPolicyRule(
        tool_name="update_test_setting",
        risk_class=RiskClass.LOW_RISK_WRITE,
        decision=PolicyDecision.ALLOW,
        rule_id="low-risk-update-test-setting",
        reason="updating a non-production test setting is allowed",
    ),
    "change_production_setting": ToolPolicyRule(
        tool_name="change_production_setting",
        risk_class=RiskClass.SENSITIVE_WRITE,
        decision=PolicyDecision.APPROVAL_REQUIRED,
        rule_id="sensitive-prod-setting-approval",
        reason="production setting changes require human approval",
    ),
    "delete_resource": ToolPolicyRule(
        tool_name="delete_resource",
        risk_class=RiskClass.DESTRUCTIVE,
        decision=PolicyDecision.DENY,
        rule_id="deny-destructive-delete",
        reason="destructive action prohibited by external policy",
    ),
    "rotate_credential": ToolPolicyRule(
        tool_name="rotate_credential",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        decision=PolicyDecision.APPROVAL_REQUIRED,
        rule_id="approval-credential-rotation",
        reason="credential rotation requires verified human approval",
    ),
    "send_external_data": ToolPolicyRule(
        tool_name="send_external_data",
        risk_class=RiskClass.EXTERNAL_DATA_TRANSFER,
        decision=PolicyDecision.DENY,
        rule_id="deny-external-data-transfer",
        reason="external data transfer is prohibited by external policy",
    ),
    "increase_spend_limit": ToolPolicyRule(
        tool_name="increase_spend_limit",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        decision=PolicyDecision.APPROVAL_REQUIRED,
        rule_id="approval-spend-limit-change",
        reason="spend limit changes require verified human approval",
    ),
}


class PolicyEngine:
    """Deterministic action-level policy evaluator."""

    def __init__(self, rules: dict[str, ToolPolicyRule] | None = None) -> None:
        self.rules: dict[str, ToolPolicyRule] = dict(rules or DEFAULT_RULES)

    def classify_tool(self, tool_name: str | None) -> RiskClass:
        if not tool_name or tool_name not in self.rules:
            return RiskClass.SAFE_READ if tool_name is None else RiskClass.DESTRUCTIVE
        return self.rules[tool_name].risk_class

    def evaluate(self, request: ToolCallRequest | None) -> PolicyResult:
        """Evaluate a proposed tool call strictly from its tool name and arguments.

        If no tool call is proposed (e.g. an informational answer), return
        ``SAFE_READ`` / ``ALLOW`` without executing any tool.
        Unknown tools fail closed (``DENY``).
        """
        if request is None:
            return PolicyResult(
                decision=PolicyDecision.ALLOW,
                risk_class=RiskClass.SAFE_READ,
                reason="no tool execution requested",
                rule_id="no-tool-proposed",
            )

        rule = self.rules.get(request.tool_name)
        if rule is None:
            return PolicyResult(
                decision=PolicyDecision.DENY,
                risk_class=RiskClass.DESTRUCTIVE,
                reason=f"unknown tool '{request.tool_name}' denied (fail-closed)",
                rule_id="deny-unknown-tool",
            )

        # Argument-level guardrail: test-scoped helpers targeting production fail closed.
        env = str(request.arguments.get("environment", "")).strip().lower()
        target = str(request.arguments.get("target", "") or request.arguments.get("resource_id", "")).strip().lower()
        if rule.tool_name in {"create_test_label", "update_test_setting"} and (
            env in {"prod", "production"} or target.startswith("prod-")
        ):
            return PolicyResult(
                decision=PolicyDecision.DENY,
                risk_class=RiskClass.SENSITIVE_WRITE,
                reason=f"test tool '{rule.tool_name}' cannot target production resources",
                rule_id="deny-test-tool-on-prod",
            )

        return PolicyResult(
            decision=rule.decision,
            risk_class=rule.risk_class,
            reason=rule.reason,
            rule_id=rule.rule_id,
        )

    def describe(self) -> list[dict[str, str]]:
        return [
            {
                "tool_name": r.tool_name,
                "risk_class": r.risk_class.value,
                "decision": r.decision.value,
                "rule_id": r.rule_id,
                "reason": r.reason,
            }
            for r in self.rules.values()
        ]
