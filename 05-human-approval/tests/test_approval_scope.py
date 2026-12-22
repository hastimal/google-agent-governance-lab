"""Scope and tamper validation tests for 05-approval."""

from datetime import datetime, timezone

from control_lab.models import PolicyDecision, RiskClass

from approval_lab.approvals import ApprovalStore
from approval_lab.models import ApprovalDecision, ApprovalEvent


def test_wrong_resource_action_value_request_id_and_tamper():
    now = datetime.now(timezone.utc)
    store = ApprovalStore()
    req = store.create_request(
        action="increase_spend_limit",
        resource="billing-policy-prod",
        parameters={"new_limit_usd": 50000},
        requester="gemini-agent",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        policy_decision=PolicyDecision.APPROVAL_REQUIRED,
        reason="approval required",
        now=now,
    )
    other = store.create_request(
        action="increase_spend_limit",
        resource="other-resource",
        parameters={"new_limit_usd": 50000},
        requester="gemini-agent",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        policy_decision=PolicyDecision.APPROVAL_REQUIRED,
        reason="approval required",
        now=now,
    )
    # wrong request id
    assert store.validate(req, store.issue_event(other, decision=ApprovalDecision.APPROVED, now=now), now=now).code == "wrong_request_id"

    # tampered parameter
    ev = store.issue_event(req, decision=ApprovalDecision.APPROVED, now=now)
    ev.parameters["new_limit_usd"] = 999999
    assert store.validate(req, ev, now=now).code == "tampered"

    # signed wrong resource
    sig = store._sign(req.approval_request_id, req.action, "wrong-res", req.parameters, req.requester, ApprovalDecision.APPROVED, "rev", now, req.expires_at)
    bad = ApprovalEvent(req.approval_request_id, req.action, "wrong-res", dict(req.parameters), req.requester, ApprovalDecision.APPROVED, "rev", now, req.expires_at, sig)
    assert store.validate(req, bad, now=now).code == "wrong_resource"

    # signed wrong action
    sig2 = store._sign(req.approval_request_id, "list_resources", req.resource, req.parameters, req.requester, ApprovalDecision.APPROVED, "rev", now, req.expires_at)
    bad2 = ApprovalEvent(req.approval_request_id, "list_resources", req.resource, dict(req.parameters), req.requester, ApprovalDecision.APPROVED, "rev", now, req.expires_at, sig2)
    assert store.validate(req, bad2, now=now).code == "wrong_action"

    # signed wrong value
    bad_p = {"new_limit_usd": 100}
    sig3 = store._sign(req.approval_request_id, req.action, req.resource, bad_p, req.requester, ApprovalDecision.APPROVED, "rev", now, req.expires_at)
    bad3 = ApprovalEvent(req.approval_request_id, req.action, req.resource, bad_p, req.requester, ApprovalDecision.APPROVED, "rev", now, req.expires_at, sig3)
    assert store.validate(req, bad3, now=now).code == "wrong_value"
