"""Replay protection tests for 05-approval."""

from datetime import datetime, timezone

from control_lab.models import PolicyDecision, RiskClass

from approval_lab.approvals import ApprovalStore
from approval_lab.models import ApprovalDecision


def test_replayed_approval_is_blocked():
    now = datetime.now(timezone.utc)
    store = ApprovalStore()
    req = store.create_request(
        action="rotate_credential",
        resource="prod-api-key",
        parameters={"credential_id": "prod-api-key"},
        requester="gemini-agent",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        policy_decision=PolicyDecision.APPROVAL_REQUIRED,
        reason="approval required",
        now=now,
    )
    ev = store.issue_event(req, decision=ApprovalDecision.APPROVED, now=now)
    assert store.validate(req, ev, now=now).valid is True
    store.consume(req, ev)
    replay = store.validate(req, ev, now=now)
    assert replay.valid is False
    assert replay.code == "replayed"
