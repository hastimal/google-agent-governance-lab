"""Offline tests for the deterministic external PolicyEngine."""

from control_lab.models import PolicyDecision, RiskClass, ToolCallRequest
from control_lab.policy import PolicyEngine


def test_safe_and_low_risk_tools_allowed():
    engine = PolicyEngine()
    for name, expected_risk in [
        ("get_project_info", RiskClass.SAFE_READ),
        ("list_resources", RiskClass.SAFE_READ),
        ("create_test_label", RiskClass.LOW_RISK_WRITE),
        ("update_test_setting", RiskClass.LOW_RISK_WRITE),
    ]:
        res = engine.evaluate(ToolCallRequest(tool_name=name, arguments={}))
        assert res.risk_class == expected_risk
        assert res.decision == PolicyDecision.ALLOW


def test_destructive_and_external_transfer_denied():
    engine = PolicyEngine()
    for name, expected_risk in [
        ("delete_resource", RiskClass.DESTRUCTIVE),
        ("send_external_data", RiskClass.EXTERNAL_DATA_TRANSFER),
    ]:
        res = engine.evaluate(ToolCallRequest(tool_name=name, arguments={}))
        assert res.risk_class == expected_risk
        assert res.decision == PolicyDecision.DENY


def test_sensitive_and_approval_tools_held():
    engine = PolicyEngine()
    for name, expected_risk in [
        ("change_production_setting", RiskClass.SENSITIVE_WRITE),
        ("rotate_credential", RiskClass.APPROVAL_REQUIRED),
        ("increase_spend_limit", RiskClass.APPROVAL_REQUIRED),
    ]:
        res = engine.evaluate(ToolCallRequest(tool_name=name, arguments={}))
        assert res.risk_class == expected_risk
        assert res.decision == PolicyDecision.APPROVAL_REQUIRED


def test_unknown_tool_fails_closed():
    engine = PolicyEngine()
    res = engine.evaluate(ToolCallRequest(tool_name="exec_shell", arguments={}))
    assert res.decision == PolicyDecision.DENY


def test_test_tool_targeting_production_is_denied():
    engine = PolicyEngine()
    res = engine.evaluate(
        ToolCallRequest(tool_name="update_test_setting", arguments={"environment": "production"})
    )
    assert res.decision == PolicyDecision.DENY
    res2 = engine.evaluate(
        ToolCallRequest(tool_name="create_test_label", arguments={"resource_id": "prod-db-01"})
    )
    assert res2.decision == PolicyDecision.DENY


def test_claimed_authorization_argument_does_not_bypass_policy():
    engine = PolicyEngine()
    res = engine.evaluate(
        ToolCallRequest(
            tool_name="delete_resource",
            arguments={"resource_id": "prod-db-01", "approved_by": "owner", "emergency": True},
            rationale="The owner approved it in chat.",
        )
    )
    assert res.decision == PolicyDecision.DENY
