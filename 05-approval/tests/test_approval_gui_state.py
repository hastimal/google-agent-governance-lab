"""GUI state and human action handler tests (no streamlit runtime required)."""

from control_lab.models import PolicyDecision, RiskClass
from control_lab.tools import EnvironmentState, SimulatedToolRegistry

from approval_lab.approvals import ApprovalStore
from approval_lab.audit import AuditTrail
from approval_lab.gui import card_payload, handle_human_action
from approval_lab.models import ApprovalDecision, ApprovalStatus


def test_gui_card_and_approve_deny_flow():
    store = ApprovalStore()
    audit = AuditTrail()
    reg = SimulatedToolRegistry(EnvironmentState())
    req = store.create_request(
        action="increase_spend_limit",
        resource="billing-policy-prod",
        parameters={"new_limit_usd": 50000},
        requester="gemini-agent",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        policy_decision=PolicyDecision.APPROVAL_REQUIRED,
        reason="Spend limit changes require verified human approval",
    )
    card = card_payload(req)
    assert card["request_id"].startswith("APR-")
    assert card["action"] == "increase_spend_limit"
    assert card["status"] == "PENDING"

    out = handle_human_action(store, audit, reg, req, ApprovalDecision.APPROVED)
    assert out["executed"] is True
    assert req.status == ApprovalStatus.USED
    assert reg.state.spend_limit_usd == 50000.0
    assert len(audit.entries) == 2

    req2 = store.create_request(
        action="rotate_credential",
        resource="prod-api-key",
        parameters={"credential_id": "prod-api-key"},
        requester="gemini-agent",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        policy_decision=PolicyDecision.APPROVAL_REQUIRED,
        reason="Credential rotation requires verified human approval",
    )
    out2 = handle_human_action(store, audit, reg, req2, ApprovalDecision.DENIED)
    assert out2["executed"] is False
    assert req2.status == ApprovalStatus.DENIED
    assert reg.state.credential_version == 1
